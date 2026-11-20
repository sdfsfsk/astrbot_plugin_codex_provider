"""Regression tests for Codex image generation and reference-image editing."""

import asyncio
import base64
import io
import json
import math
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image as PILImage

from astrbot.core.message.components import Image, Reply
from astrbot.core.platform.astr_message_event import Metric
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)
from astrbot_plugin_codex_provider import codex_source
from astrbot_plugin_codex_provider import main as plugin_main

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def _access_token(account_id: str = "image-account") -> str:
    """Build a non-secret JWT-shaped token for request tests."""

    def encode(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return (
        f"{encode({'alg': 'none'})}."
        f"{encode({'https://api.openai.com/auth': {'chatgpt_account_id': account_id}})}."
        "signature"
    )


class _FakeImageResponse:
    status_code = 200
    text = ""

    @staticmethod
    def json() -> dict:
        return {"data": [{"b64_json": base64.b64encode(PNG_1X1).decode()}]}


class _FakeEvent:
    def __init__(self, messages=None):
        self._messages = messages or []
        self.sent = []

    def get_messages(self):
        return self._messages

    @staticmethod
    def plain_result(text: str):
        return ("text", text)

    @staticmethod
    def image_result(path: str):
        return ("image", path)

    async def send(self, result) -> None:
        self.sent.append(result)


@pytest.mark.asyncio
async def test_llm_tool_forwards_current_message_images(monkeypatch) -> None:
    """The LLM tool must edit instead of silently falling back to generation."""
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    provider = SimpleNamespace(
        generate_image=AsyncMock(return_value=PNG_1X1), provider_config={}
    )
    monkeypatch.setitem(
        codex_source._PLUGIN_SETTINGS, "image_model", "gpt-image-2.5-flare"
    )
    plugin._get_codex_provider = lambda: provider
    plugin._collect_message_images = AsyncMock(
        return_value=["data:image/png;base64,reference"]
    )
    monkeypatch.setattr(
        plugin_main.CodexProviderPlugin,
        "_save_generated_image",
        staticmethod(lambda _data: Path("generated.png")),
    )
    event = _FakeEvent()

    result = await plugin.codex_generate_image(event, "Remove the text on the right")

    provider.generate_image.assert_awaited_once_with(
        "Remove the text on the right",
        ["data:image/png;base64,reference"],
        model="gpt-image-2.5-flare",
    )
    assert "已编辑" in result
    assert "图片编辑中" in event.sent[0][1]
    assert "gpt-image-2.5-flare" in event.sent[0][1]
    assert event.sent[1] == ("image", "generated.png")


@pytest.mark.asyncio
async def test_collect_images_tries_past_bad_refs_and_deduplicates(monkeypatch) -> None:
    """Bad early references must not consume the five valid-image slots."""
    calls = []

    async def resolve(ref, *, media_type, strict):
        calls.append((ref, media_type, strict))
        if ref == "bad-ref":
            raise ValueError("bad image")
        return SimpleNamespace(to_data_url=lambda: f"data:image/png;base64,{ref}")

    monkeypatch.setattr(
        plugin_main,
        "resolve_media_ref_to_base64_data",
        resolve,
    )
    event = _FakeEvent(
        [
            Reply(id="quoted-message", chain=[Image(file="quoted-ref")]),
            Image(file="bad-ref"),
            Image(file="current-ref"),
        ]
    )

    images = await plugin_main.CodexProviderPlugin._collect_message_images(event)

    assert images == [
        "data:image/png;base64,current-ref",
        "data:image/png;base64,quoted-ref",
    ]
    assert calls == [
        ("bad-ref", "image", True),
        ("current-ref", "image", True),
        ("quoted-ref", "image", True),
    ]


@pytest.mark.asyncio
async def test_collect_images_fails_closed_when_all_refs_are_unreadable(
    monkeypatch,
) -> None:
    """An unreadable edit input must never be downgraded to text-to-image."""
    monkeypatch.setattr(
        plugin_main,
        "resolve_media_ref_to_base64_data",
        AsyncMock(side_effect=ValueError("download failed")),
    )
    event = _FakeEvent([Image(file="bad-ref")])

    with pytest.raises(ValueError, match="已取消改图"):
        await plugin_main.CodexProviderPlugin._collect_message_images(event)


@pytest.mark.asyncio
async def test_provider_uses_edit_endpoint_and_preservation_prompt(monkeypatch) -> None:
    """Reference images must be sent to the Codex JSON edit endpoint."""
    captured = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured["client"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, *, json, headers):
            captured["url"] = url
            captured["body"] = json
            captured["headers"] = headers
            return _FakeImageResponse()

    monkeypatch.setattr(codex_source.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        codex_source,
        "get_codex_settings",
        lambda: {"image_quality": "auto", "image_model": "gpt-image-2.5-flare"},
    )
    token = _access_token()
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        chosen_api_key=token,
        provider_config={
            "api_base": "https://chatgpt.com/backend-api/codex",
            "proxy": None,
        },
    )
    reference = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode()

    result = await codex_source.ProviderCodex.generate_image(
        provider,
        "Remove the text on the right",
        [reference],
    )

    assert result == PNG_1X1
    assert captured["url"].endswith("/images/edits")
    assert captured["body"]["images"] == [{"image_url": reference}]
    assert "exact source canvas" in captured["body"]["prompt"]
    assert captured["body"]["prompt"].endswith("Remove the text on the right")
    assert {"output_format", "frame_count", "frame_duration_ms"}.isdisjoint(
        captured["body"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected", "forbidden"),
    [
        (
            {
                "error": {
                    "message": (
                        "Your request was rejected by the safety system. "
                        "Include the request ID request-12345678."
                    ),
                    "code": "image_generation_user_error",
                }
            },
            "请求被 OpenAI 安全系统拒绝",
            "Your request was rejected",
        ),
        (
            {
                "error": {
                    "message": (
                        "Invalid value for quality; Bearer opaque-bearer-token "
                        "sk-1234567890abcdefghijklmnop"
                    ),
                    "code": "invalid_value",
                }
            },
            "Invalid value for quality",
            "opaque-bearer-token",
        ),
        (
            {"debug": "internal-secret"},
            "未提供可解析原因",
            "internal-secret",
        ),
    ],
)
async def test_provider_surfaces_safe_image_error_detail(
    monkeypatch, payload, expected, forbidden
) -> None:
    """Structured image failures should explain the cause without leaking tokens."""

    class ErrorResponse:
        status_code = 400
        content = json.dumps(payload).encode()

        @staticmethod
        def json():
            return payload

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, *, json, headers):
            return ErrorResponse()

    monkeypatch.setattr(codex_source.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        codex_source,
        "get_codex_settings",
        lambda: {"image_quality": "auto", "image_model": "gpt-image-2.5-flare"},
    )
    token = _access_token()
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        chosen_api_key=token,
        provider_config={
            "api_base": "https://chatgpt.com/backend-api/codex",
            "proxy": None,
        },
    )

    with pytest.raises(RuntimeError) as exc_info:
        await codex_source.ProviderCodex.generate_image(provider, "Draw a blue cat")

    message = str(exc_info.value)
    assert "HTTP 400" in message
    assert expected in message
    assert forbidden not in message
    assert "sk-1234567890abcdefghijklmnop" not in message


@pytest.mark.asyncio
async def test_provider_keeps_generation_prompt_unchanged(monkeypatch) -> None:
    """Pure generation must not receive image-edit preservation instructions."""
    captured = {}

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, url, *, json, headers):
            captured["url"] = url
            captured["body"] = json
            return _FakeImageResponse()

    monkeypatch.setattr(codex_source.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        codex_source,
        "get_codex_settings",
        lambda: {"image_quality": "auto", "image_model": "gpt-image-2.5-flare"},
    )
    token = _access_token()
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        chosen_api_key=token,
        provider_config={
            "api_base": "https://chatgpt.com/backend-api/codex",
            "proxy": None,
        },
    )

    await codex_source.ProviderCodex.generate_image(
        provider,
        "Draw a blue cat",
    )

    assert captured["url"].endswith("/images/generations")
    assert captured["body"]["prompt"] == "Draw a blue cat"
    assert "images" not in captured["body"]


def _sprite_bytes(frames: int = 9, *, static: bool = False) -> bytes:
    output = io.BytesIO()
    columns = math.isqrt(frames - 1) + 1
    rows = (frames + columns - 1) // columns
    sheet = PILImage.new("RGB", (columns * 32, rows * 32), "white")
    for index in range(frames):
        row, column = divmod(index, columns)
        color = "red" if static else (index * 25 % 256, 80, 150)
        sheet.paste(color, (column * 32, row * 32, (column + 1) * 32, (row + 1) * 32))
    sheet.save(output, format="PNG")
    return output.getvalue()


GIF_PREVIEW_REFUSAL = {"detail": "GIF output is not enabled for this request."}
GIF_FIELDS = {"output_format", "frame_count", "frame_duration_ms"}


def _gif_bytes(frames: int = 2) -> bytes:
    output = io.BytesIO()
    images = [PILImage.new("RGB", (32, 32), (i * 10, 30, 150)) for i in range(frames)]
    images[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=40,
        loop=0,
    )
    return output.getvalue()


def _provider_with_image(
    monkeypatch, *responses: bytes | httpx.Response | httpx.HTTPError, frames=9, fps=10
):
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = responses[len(requests) - 1]
        if isinstance(response, httpx.HTTPError):
            raise response
        if isinstance(response, bytes):
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(response).decode()}]}
            )
        return response

    client = httpx.AsyncClient
    monkeypatch.setattr(
        codex_source.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs),
    )
    monkeypatch.setattr(
        codex_source,
        "get_codex_settings",
        lambda: {
            "image_quality": "auto",
            "image_model": "gpt-image-2.6-sunburst",
            "gif_frames": frames,
            "gif_fps": fps,
        },
    )
    token = _access_token()
    provider = SimpleNamespace(
        _maybe_refresh_token=AsyncMock(),
        _active_token=lambda: token,
        provider_config={"proxy": None},
    )
    provider.generate_image = partial(
        codex_source.ProviderCodex.generate_image, provider
    )
    return provider, requests


@pytest.mark.asyncio
@pytest.mark.parametrize("with_reference", [False, True])
@pytest.mark.parametrize("native", [True, False])
async def test_gif_tool_saves_and_sends_actual_animation(
    monkeypatch, tmp_path, with_reference, native
) -> None:
    gif = _gif_bytes(9)
    responses = (
        (gif,)
        if native
        else (httpx.Response(400, json=GIF_PREVIEW_REFUSAL), _sprite_bytes())
    )
    provider, requests = _provider_with_image(monkeypatch, *responses, fps=24)
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    plugin._get_codex_provider = lambda: provider
    reference = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode()
    plugin._collect_message_images = AsyncMock(
        return_value=[reference] if with_reference else []
    )
    monkeypatch.setattr(plugin_main, "get_astrbot_temp_path", lambda: str(tmp_path))
    model = "gpt-image-2.6-sunburst"
    monkeypatch.setattr(
        plugin_main, "resolve_image_model", AsyncMock(return_value=model)
    )
    event = _FakeEvent()

    result = await plugin.codex_generate_image(event, "让角色眨眼", animated=True)

    assert "GIF 动图已" in result
    output = Path(event.sent[-1][1])
    assert output.suffix == ".gif"
    data = await asyncio.to_thread(output.read_bytes)
    with PILImage.open(io.BytesIO(data)) as image:
        assert image.n_frames == 9
        assert image.info["loop"] == 0
    assert len(requests) == (1 if native else 2)
    bodies = [json.loads(request.content) for request in requests]
    assert bodies[0]["output_format"] == "gif"
    assert bodies[0]["frame_count"] == 9
    assert bodies[0]["frame_duration_ms"] == 40
    assert "sprite sheet" not in bodies[0]["prompt"]
    if native:
        assert data == gif
    else:
        assert "exactly 3 rows and 3 columns" in bodies[1]["prompt"]
        assert GIF_FIELDS.isdisjoint(bodies[1])
    endpoint = "edits" if with_reference else "generations"
    for request, body in zip(requests, bodies, strict=True):
        assert (
            str(request.url)
            == f"{codex_source.CODEX_DEFAULT_API_BASE}/images/{endpoint}"
        )
        assert body["model"] == model
        assert "让角色眨眼" in body["prompt"]
        if with_reference:
            assert body["images"] == [{"image_url": reference}]
            assert "allowing the requested motion" in body["prompt"]
        else:
            assert "images" not in body


@pytest.mark.asyncio
async def test_gif_command_detects_chinese_adjacent_gif(monkeypatch, tmp_path) -> None:
    provider, requests = _provider_with_image(
        monkeypatch, _gif_bytes(), frames=2, fps=1
    )
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    plugin._get_codex_provider = lambda: provider
    monkeypatch.setattr(plugin_main, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(
        plugin_main,
        "resolve_image_model",
        AsyncMock(return_value="gpt-image-2.6-flare"),
    )
    output = [
        part async for part in plugin.codex_image(_FakeEvent(), "生成gif，眨眨眼")
    ]

    assert "GIF 动图生成中" in output[0][1]
    assert output[-1][0] == "image"
    assert Path(output[-1][1]).suffix == ".gif"
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body["output_format"] == "gif"
    assert body["frame_count"] == 2
    assert body["frame_duration_ms"] == 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("image_data", [PNG_1X1, b"GIF89a", _sprite_bytes(static=True)])
async def test_invalid_or_static_sprite_is_rejected(monkeypatch, image_data) -> None:
    provider, requests = _provider_with_image(
        monkeypatch, httpx.Response(400, json=GIF_PREVIEW_REFUSAL), image_data
    )

    with pytest.raises(RuntimeError, match="PNG|太小|动作变化"):
        await provider.generate_image("Make a GIF", animated=True)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_gif_above_native_frame_limit_uses_storyboard_directly(
    monkeypatch,
) -> None:
    provider, requests = _provider_with_image(monkeypatch, _sprite_bytes(17), frames=17)

    data = await provider.generate_image("Make a GIF", animated=True)

    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert GIF_FIELDS.isdisjoint(body)
    assert "first 17 cells" in body["prompt"]
    with PILImage.open(io.BytesIO(data)) as image:
        assert image.n_frames == 17


@pytest.mark.asyncio
async def test_native_gif_refusal_in_nested_error_can_use_storyboard(
    monkeypatch,
) -> None:
    provider, requests = _provider_with_image(
        monkeypatch,
        httpx.Response(
            400,
            json={"error": {"message": "GIF output is not supported for this model."}},
        ),
        _sprite_bytes(),
    )

    data = await provider.generate_image("Make a GIF", animated=True)

    assert len(requests) == 2
    with PILImage.open(io.BytesIO(data)) as image:
        assert image.n_frames == 9


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        (
            httpx.Response(
                400, json={"error": {"message": "Rejected by the safety system."}}
            ),
            RuntimeError,
            "安全系统",
        ),
        (
            httpx.Response(400, json={"detail": "Unsupported size."}),
            RuntimeError,
            "Unsupported size",
        ),
        (httpx.Response(403, json=GIF_PREVIEW_REFUSAL), PermissionError, "HTTP 403"),
        (httpx.Response(429, json=GIF_PREVIEW_REFUSAL), RuntimeError, "HTTP 429"),
        (httpx.Response(500), RuntimeError, "HTTP 500"),
        (httpx.ReadTimeout("read timed out"), httpx.ReadTimeout, "timed out"),
        (PNG_1X1, RuntimeError, "原生 GIF 校验失败"),
        (_gif_bytes(1), RuntimeError, "多帧"),
        (_gif_bytes()[:-1], RuntimeError, "不是完整的 GIF"),
        (_gif_bytes(17), RuntimeError, "超.安全上限"),
    ],
)
async def test_native_gif_does_not_resubmit_other_failures(
    monkeypatch, response, error, message
) -> None:
    provider, requests = _provider_with_image(monkeypatch, response)

    with pytest.raises(error, match=message):
        await provider.generate_image("Make a GIF", animated=True)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_gif_tool_does_not_send_identical_frames(monkeypatch, tmp_path) -> None:
    provider, _ = _provider_with_image(
        monkeypatch,
        httpx.Response(400, json=GIF_PREVIEW_REFUSAL),
        _sprite_bytes(static=True),
    )
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    plugin._get_codex_provider = lambda: provider
    plugin._collect_message_images = AsyncMock(return_value=[])
    monkeypatch.setattr(plugin_main, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(
        plugin_main,
        "resolve_image_model",
        AsyncMock(return_value="gpt-image-2.5-flare"),
    )
    event = _FakeEvent()

    result = await plugin.codex_generate_image(event, "生成动图")

    assert "动作变化" in result
    assert all(kind != "image" for kind, _ in event.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False])
async def test_generated_gif_reaches_onebot_without_flattening(
    monkeypatch, tmp_path, native
) -> None:
    gif = _gif_bytes(9)
    responses = (
        (gif,)
        if native
        else (httpx.Response(400, json=GIF_PREVIEW_REFUSAL), _sprite_bytes())
    )
    provider, _ = _provider_with_image(monkeypatch, *responses)
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    plugin._get_codex_provider = lambda: provider
    plugin._collect_message_images = AsyncMock(return_value=[])
    monkeypatch.setattr(plugin_main, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(
        plugin_main,
        "resolve_image_model",
        AsyncMock(return_value="gpt-image-2.5-flare"),
    )
    monkeypatch.setattr(Metric, "upload", AsyncMock())
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE
    message.self_id = "999"
    message.session_id = message.group_id = "42"
    message.message_id = "gif-test"
    message.sender = MessageMember(user_id="123", nickname="test")
    message.message = []
    message.message_str = "生成GIF"
    message.raw_message = {}
    bot = SimpleNamespace(send_group_msg=AsyncMock())
    event = AiocqhttpMessageEvent(
        "生成GIF", message, PlatformMetadata("aiocqhttp", "test", "test"), "42", bot
    )

    result = await plugin.codex_generate_image(event, "让角色眨眼", animated=True)
    await asyncio.sleep(0)

    assert "GIF 动图已" in result
    assert bot.send_group_msg.await_count == 2
    payload = bot.send_group_msg.await_args.kwargs["message"]
    assert payload[0]["type"] == "image"
    encoded = payload[0]["data"]["file"]
    assert encoded.startswith("base64://")
    data = base64.b64decode(encoded.removeprefix("base64://"))
    if native:
        assert data == gif
    with PILImage.open(io.BytesIO(data)) as image:
        assert image.format == "GIF"
        assert image.n_frames == 9
