"""Usage, model discovery, and search boundary tests."""

import base64
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from astrbot_plugin_codex_provider import codex_source


def _access_token() -> str:
    def encode(value: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return (
        f"{encode({'alg': 'none'})}."
        f"{encode({'exp': int(time.time()) + 3600, 'https://api.openai.com/auth': {'chatgpt_account_id': 'account'}})}."
        "signature"
    )


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.text = ""

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def model_transport(monkeypatch):
    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        codex_source,
        "_PLUGIN_SETTINGS",
        {**codex_source.get_codex_settings(), "client_version": "auto"},
    )
    monkeypatch.setattr(
        codex_source,
        "_latest_codex_client_version",
        codex_source.CODEX_FALLBACK_CLIENT_VERSION,
    )

    def install(handler):
        captured = {}

        def make_client(**kwargs):
            captured.update(kwargs)
            return async_client(
                transport=httpx.MockTransport(handler),
                follow_redirects=kwargs.get("follow_redirects", False),
            )

        monkeypatch.setattr(codex_source.httpx, "AsyncClient", make_client)
        return captured

    return install


@pytest.mark.asyncio
async def test_usage_refreshes_before_request(monkeypatch) -> None:
    token = _access_token()
    async_client = httpx.AsyncClient
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/backend-api/wham/usage":
            return httpx.Response(
                200,
                json={
                    "plan_type": "pro",
                    "rate_limit_reset_credits": {
                        "available_count": 2,
                        "applicable_available_count": 1,
                    },
                },
            )
        assert request.url.path == "/backend-api/wham/rate-limit-reset-credits"
        return httpx.Response(
            200,
            json={
                "immediate_reset_purchase_eligible": False,
                "credits": [
                    {
                        "id": "sensitive-card-id",
                        "status": "available",
                        "expires_at": "2099-01-01T00:00:00Z",
                    },
                    {"status": "redeemed", "expires_at": "2098-01-01T00:00:00Z"},
                ],
            },
        )

    monkeypatch.setattr(
        codex_source.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        provider_config={
            "api_base": codex_source.CODEX_DEFAULT_API_BASE,
            "proxy": None,
        },
    )

    usage = await codex_source.ProviderCodex.fetch_usage(provider)

    provider._maybe_refresh_token.assert_awaited_once()
    assert [request.method for request in requests] == ["GET", "GET"]
    for request in requests:
        assert request.url.host == "chatgpt.com"
        assert request.headers["authorization"] == f"Bearer {token}"
        assert request.headers["chatgpt-account-id"] == "account"
    report = codex_source.format_codex_usage(usage)
    assert len(report) == 1
    assert report[0].startswith("重置卡 2 张 · 可用 1 张 · 最早 ")
    assert "到期" in report[0]
    assert "sensitive-card-id" not in str(usage)


@pytest.mark.asyncio
async def test_reset_details_failure_keeps_live_usage(monkeypatch) -> None:
    async_client = httpx.AsyncClient

    def handler(request):
        if request.url.path == "/backend-api/wham/usage":
            return httpx.Response(
                200,
                json={
                    "plan_type": "plus",
                    "rate_limit_reset_credits": {
                        "available_count": 1,
                        "applicable_available_count": 0,
                    },
                },
            )
        return httpx.Response(403)

    monkeypatch.setattr(
        codex_source.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=_access_token,
        provider_config={},
    )
    usage = await codex_source.ProviderCodex.fetch_usage(provider)
    report = codex_source.format_codex_usage(usage)
    assert report == ["重置卡 1 张 · 可用 0 张"]


@pytest.mark.asyncio
async def test_usage_query_can_reuse_the_report_credential(monkeypatch) -> None:
    async_client = httpx.AsyncClient
    token = _access_token()

    def handler(request):
        assert request.headers["authorization"] == f"Bearer {token}"
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        codex_source.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: "different-token",
        provider_config={},
    )
    await codex_source.ProviderCodex.fetch_usage(provider, token=token)
    provider._maybe_refresh_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_rejects_malformed_success_envelope(monkeypatch) -> None:
    token = _access_token()

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, *, json, headers):
            return FakeResponse([])

    monkeypatch.setattr(codex_source.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        codex_source,
        "get_codex_settings",
        lambda: {"search_mode": "live", "search_context_size": "medium"},
    )
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        get_model=lambda: "gpt-5.6-sol",
        provider_config={
            "api_base": codex_source.CODEX_DEFAULT_API_BASE,
            "proxy": None,
        },
    )

    with pytest.raises(RuntimeError, match="响应格式异常"):
        await codex_source.ProviderCodex.search_web(provider, "query")


@pytest.mark.asyncio
@pytest.mark.parametrize("remote_models", [[], ["future-model"]])
async def test_model_discovery_refreshes_before_fetch(remote_models) -> None:
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: "token",
        _fetch_remote_models=AsyncMock(return_value=remote_models),
    )

    models = await codex_source.ProviderCodex.get_models(provider)

    provider._maybe_refresh_token.assert_awaited_once()
    provider._fetch_remote_models.assert_awaited_once_with("token")
    assert models == remote_models


@pytest.mark.asyncio
async def test_model_discovery_refreshes_official_version_and_catalog(
    model_transport,
) -> None:
    token = _access_token()
    requests = []
    releases = iter(("0.162.0", "0.170.0"))

    def handle(request):
        requests.append(request)
        if request.url.host == "registry.npmjs.org":
            assert str(request.url) == codex_source.CODEX_RELEASE_TAGS_URL
            assert "authorization" not in request.headers
            assert "chatgpt-account-id" not in request.headers
            return httpx.Response(200, json={"latest": next(releases)})

        # Old clients can get HTTP 200 while newer models are silently omitted.
        models = [
            {"slug": "gpt-6.1-sol", "visibility": "list"},
            {"slug": "hidden-model", "visibility": "hide"},
            {"id": "legacy-id"},
            {"slug": "gpt-6.1-sol"},
            None,
        ]
        if request.url.params["client_version"] == "0.170.0":
            models.insert(0, {"slug": "gpt-6.2-sol", "visibility": "list"})
        return httpx.Response(200, json={"models": models})

    client_options = model_transport(handle)
    provider = SimpleNamespace(
        provider_config={"proxy": "http://127.0.0.1:10808"},
    )

    first = await codex_source.ProviderCodex._fetch_remote_models(provider, token)
    second = await codex_source.ProviderCodex._fetch_remote_models(provider, token)

    assert first == ["gpt-6.1-sol", "legacy-id"]
    assert second == ["gpt-6.2-sol", "gpt-6.1-sol", "legacy-id"]
    assert len(requests) == 4
    for request, version in zip(requests[1::2], ("0.162.0", "0.170.0"), strict=True):
        assert (
            str(request.url).split("?")[0]
            == codex_source.CODEX_DEFAULT_API_BASE + "/models"
        )
        assert request.url.params["client_version"] == version
        assert request.headers["user-agent"].startswith(f"codex_cli_rs/{version} ")
        assert request.headers["authorization"] == f"Bearer {token}"
        assert request.headers["chatgpt-account-id"] == "account"
    assert client_options["proxy"] == "http://127.0.0.1:10808"
    assert client_options["follow_redirects"] is False


@pytest.mark.asyncio
async def test_model_discovery_uses_last_version_when_release_lookup_fails(
    model_transport,
) -> None:
    releases = iter(
        (httpx.Response(200, json={"latest": "1.2.3"}), httpx.Response(503))
    )
    models = iter(("model-one", "model-two"))

    def handle(request):
        if request.url.host == "registry.npmjs.org":
            return next(releases)
        assert request.url.params["client_version"] == "1.2.3"
        return httpx.Response(200, json={"models": [{"slug": next(models)}]})

    model_transport(handle)
    provider = SimpleNamespace(provider_config={})

    assert await codex_source.ProviderCodex._fetch_remote_models(provider, "token") == [
        "model-one"
    ]
    assert await codex_source.ProviderCodex._fetch_remote_models(provider, "token") == [
        "model-two"
    ]


@pytest.mark.asyncio
async def test_model_discovery_uses_configured_version_without_release_lookup(
    model_transport,
) -> None:
    def handle(request):
        assert request.url.host == "chatgpt.com"
        assert request.url.params["client_version"] == "1.2.3"
        assert request.headers["user-agent"].startswith("codex_cli_rs/1.2.3 ")
        return httpx.Response(200, json={"models": [{"slug": "pinned-version-model"}]})

    model_transport(handle)
    codex_source.update_codex_settings({"client_version": " 1.2.3 "})
    provider = SimpleNamespace(provider_config={}, _active_token=_access_token)

    models = await codex_source.ProviderCodex._fetch_remote_models(
        provider, _access_token()
    )

    assert models == ["pinned-version-model"]
    headers = codex_source.ProviderCodex._codex_request_headers(provider)
    assert headers["User-Agent"].startswith("codex_cli_rs/1.2.3 ")
    codex_source.update_codex_settings({"client_version": "AUTO"})
    assert codex_source.get_codex_settings()["client_version"] == "auto"


def test_invalid_model_client_version_uses_auto(model_transport) -> None:
    codex_source.update_codex_settings({"client_version": "1.2.3\r\nExtra-Header: x"})
    assert codex_source.get_codex_settings()["client_version"] == "auto"


@pytest.mark.parametrize("user_agent_header", ["User-Agent", "user-agent"])
def test_saved_client_headers_are_upgraded(monkeypatch, user_agent_header) -> None:
    def init_parent(self, config, settings):
        self.provider_config = config
        self.api_keys = ["token"]
        self.client = SimpleNamespace(api_key="token")

    monkeypatch.setattr(codex_source.ProviderOpenAIResponses, "__init__", init_parent)
    monkeypatch.setattr(codex_source, "load_auth_store", lambda: {})
    monkeypatch.setattr(
        codex_source.ProviderCodex, "_warn_token_state", lambda self: None
    )
    saved_headers = {
        user_agent_header: "codex_cli_rs/0.153.4 (Windows 10.0.22631; x86_64)",
        "Originator": "codex_cli_rs",
        "X-Custom-Header": "keep-me",
    }

    provider = codex_source.ProviderCodex({"custom_headers": saved_headers}, {})

    headers = httpx.Headers(provider.provider_config["custom_headers"])
    assert headers.get_list("user-agent") == [
        codex_source.CODEX_STATIC_HEADERS["User-Agent"]
    ]
    assert headers.get_list("originator") == ["codex_cli_rs"]
    assert headers["x-custom-header"] == "keep-me"
    assert "0.153.4" in saved_headers[user_agent_header]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403, 429, 500])
async def test_model_discovery_http_failure_is_visible(
    model_transport, status_code
) -> None:
    codex_source.update_codex_settings({"client_version": "1.2.3"})
    model_transport(lambda _: httpx.Response(status_code))
    provider = codex_source.ProviderCodex.__new__(codex_source.ProviderCodex)
    provider.provider_config = {}
    provider._maybe_refresh_token = AsyncMock()
    provider._active_token = _access_token

    with pytest.raises(ValueError, match=f"HTTP {status_code}"):
        await provider.get_models()


@pytest.mark.asyncio
async def test_model_discovery_without_token_prompts_for_login() -> None:
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: "",
        _fetch_remote_models=AsyncMock(),
    )

    with pytest.raises(ValueError, match="请先登录"):
        await codex_source.ProviderCodex.get_models(provider)

    provider._fetch_remote_models.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_discovery_network_failure_keeps_error_safe(monkeypatch) -> None:
    token = _access_token()
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        _fetch_remote_models=AsyncMock(
            side_effect=httpx.ConnectError(f"Bearer {token}")
        ),
    )
    warning = Mock()
    monkeypatch.setattr(codex_source.logger, "warning", warning)

    with pytest.raises(ValueError, match="ConnectError") as exc:
        await codex_source.ProviderCodex.get_models(provider)

    warning.assert_called_once()
    assert token not in str(exc.value)
    assert token not in str(warning.call_args)
