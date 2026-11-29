"""Exercise account-scoped persisted usage and real-time pricing."""

import httpx
import pytest

from astrbot_plugin_codex_provider import codex_usage, usage_store

PRICING = """
### Standard pricing data
| Model | Short context input | Short context output | Short context cached input | Long context input |
| --- | --- | --- | --- | --- |
| latest-codex | $2 | $10 | $0.10 | $4 |
| Model | Input | Output | Cached input |
| --- | --- | --- | --- |
| gpt-5.4 (<272K context length) | $2.50 | $15 | $0.25 |
| no-cache-price | $2 | $10 | - |

### Fast pricing data
| Model | Input | Output | Cached input |
| --- | --- | --- | --- |
| latest-codex | $4 | $20 | $0.20 |
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("price_status", [200, 503])
async def test_summary_reads_recorded_models_and_public_prices(
    monkeypatch, tmp_path, price_status
) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    usage_store.record_usage("alpha", "response-1", "latest-codex", 3000, 2000, 300)
    usage_store.record_usage("alpha", "response-1", "latest-codex", 3000, 2000, 300)
    usage_store.record_usage("alpha", "response-2", "latest-codex", 1000, 0, 100)
    usage_store.record_usage("alpha", "response-3", "no-cache-price", 0, None, 20)
    usage_store.record_usage("alpha", "response-4", "gpt-5.4", 100, None, 10)
    usage_store.record_usage("beta", "response-1", "other-model", 9000, 100, 11)
    async_client = httpx.AsyncClient
    requests = []

    def handler(request):
        requests.append(request)
        assert str(request.url) == codex_usage.OPENAI_PRICING_URL
        assert "authorization" not in request.headers
        assert "chatgpt-account-id" not in request.headers
        return httpx.Response(price_status, text=PRICING)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    report = await codex_usage.format_model_usage("alpha", None)
    model_line = "latest-codex · 4,400 Token · 入 4,000 / 出 400 · 缓存命中 50.0%"
    assert report == [
        model_line + (" · 约 $0.0082" if price_status == 200 else ""),
        "gpt-5.4 · 110 Token · 入 100 / 出 10",
        "no-cache-price · 20 Token",
    ]
    assert usage_store.read_usage("beta") == [("other-model", 9000, 100, 11, 9000)]
    assert await codex_usage.format_model_usage("unrecorded", None) == []
    assert len(requests) == 1
    await codex_usage.format_model_usage("alpha", None)
    assert len(requests) == 2
