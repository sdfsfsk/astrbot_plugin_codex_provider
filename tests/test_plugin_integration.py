"""AstrBot command, tool-schema, policy, and citation integration tests."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.register import llm_tools, provider_cls_map
from astrbot_plugin_codex_provider import main as plugin_main


class FakeConfig(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = 0

    def save_config(self):
        self.saved += 1


class FakeContext:
    def __init__(self, conf=None, manager=None):
        self.conf = conf or FakeConfig(provider_settings={"web_search": True})
        self.manager = manager
        self.provider_manager = SimpleNamespace(
            provider_insts=[],
            terminate_provider=AsyncMock(),
        )
        self.activate_llm_tool_async = AsyncMock(return_value=True)
        self.deactivate_llm_tool_async = AsyncMock(return_value=True)

    def get_config(self):
        return self.conf

    def get_llm_tool_manager(self):
        return self.manager


class FakeEvent:
    def __init__(self, *, private=False):
        self.private = private
        self.sent = []

    def is_private_chat(self):
        return self.private

    @staticmethod
    def plain_result(text):
        return text

    async def send(self, result):
        self.sent.append(result)


def _plugin(context, config=None):
    plugin = plugin_main.CodexProviderPlugin.__new__(plugin_main.CodexProviderPlugin)
    plugin.context = context
    plugin.config = config or FakeConfig()
    plugin._login_in_progress = False
    plugin._login_task = None
    plugin._usage_cleanup_task = None
    plugin._usage_cleanup_stop = asyncio.Event()
    plugin._usage_period = plugin.config.get("usage_period", "30d")
    return plugin


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["qq_official", "qq_official_webhook", "webchat"])
async def test_usage_command_uses_the_active_provider_and_compact_layout(
    monkeypatch, platform
):
    provider = plugin_main.ProviderCodex.__new__(plugin_main.ProviderCodex)
    provider.provider_config = {"proxy": None}
    provider.usage_token = AsyncMock(return_value="captured")
    provider.fetch_usage = AsyncMock(
        return_value={
            "plan_type": "plus",
            "rate_limit": {
                "primary_window": {"used_percent": 52, "limit_window_seconds": 604800}
            },
            "rate_limit_reset_credits": {"available_count": 0},
            "reset_credit_details": {"immediate_reset_purchase_eligible": False},
        }
    )
    model_usage = AsyncMock(return_value=["gpt-6.2-sol · 100 Token · 缓存 40.0%"])
    monkeypatch.setattr(plugin_main, "codex_usage_account", lambda _: "active-account")
    monkeypatch.setattr(plugin_main, "format_model_usage", model_usage)
    context = SimpleNamespace(
        get_using_provider_async=AsyncMock(return_value=provider),
        get_config=lambda: {"timezone": "Asia/Hong_Kong"},
    )
    cutoff = Mock(return_value=123456)
    monkeypatch.setattr(plugin_main, "usage_cutoff", cutoff)
    plugin = _plugin(context, FakeConfig(usage_period="7d"))
    event = SimpleNamespace(
        unified_msg_origin="current-session",
        get_platform_name=lambda: platform,
        send=AsyncMock(),
        stop_event=Mock(),
    )
    event.plain_result = lambda text: AstrMessageEvent.plain_result(event, text)

    result = [part async for part in plugin.codex_usage(event)]
    provider.fetch_usage.assert_awaited_once_with(token="captured")
    model_usage.assert_awaited_once_with("active-account", None, since=123456)
    cutoff.assert_called_once_with("7d", "Asia/Hong_Kong")
    context.get_using_provider_async.assert_awaited_once_with("current-session")
    if platform.startswith("qq_official"):
        event.send.assert_awaited_once()
        event.stop_event.assert_called_once()
        assert not result
        message = event.send.await_args.args[0]
        assert message.use_markdown_ is True
        assert message.get_plain_text().startswith("## Codex 订阅用量 · plus\n- ")
    else:
        event.send.assert_not_awaited()
        message = result[0]
        assert message.use_t2i_ is False
    report = message.get_plain_text()
    assert "模型用量 · 近 7 天" in report
    assert "52%" not in report
    assert "剩 48%" in report and "gpt-6.2-sol" in report
    assert "重置卡" not in report and "付费" not in report and "<br" not in report


@pytest.mark.asyncio
async def test_usage_cleanup_runs_and_stops_on_unload(monkeypatch) -> None:
    plugin = _plugin(FakeContext(), FakeConfig(usage_period="today"))
    monkeypatch.setattr(plugin_main, "usage_cutoff", Mock(return_value=123456))
    loop = asyncio.get_running_loop()
    started = asyncio.Event()

    def signal_cleanup(_):
        loop.call_soon_threadsafe(started.set)
        return 1

    prune = Mock(side_effect=signal_cleanup)
    monkeypatch.setattr(plugin_main, "prune_usage", prune)
    monkeypatch.setattr(plugin_main, "load_auth_store", lambda: {})
    monkeypatch.setattr(plugin, "_harden_tool_schemas", Mock())
    monkeypatch.setattr(plugin, "_apply_web_search_policy", AsyncMock())
    monkeypatch.setattr(plugin, "_restore_web_search_policy", AsyncMock())
    try:
        await plugin.initialize()
        await asyncio.wait_for(started.wait(), timeout=3)
        await asyncio.wait_for(plugin.terminate(), timeout=3)
        assert plugin._usage_cleanup_task.done()
        prune.assert_called_once_with(123456)
    finally:
        plugin._usage_cleanup_stop.set()
        if plugin._usage_cleanup_task:
            await plugin._usage_cleanup_task
        plugin_main._register_codex_provider()


def test_tool_schemas_require_primary_args_and_default_reference_mode() -> None:
    image_tool = SimpleNamespace(
        parameters={
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "use_reference_images": {"type": "boolean"},
                "animated": {"type": "boolean"},
            },
        }
    )
    search_tool = SimpleNamespace(
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
        }
    )
    manager = SimpleNamespace(
        get_func=lambda name: {
            "codex_generate_image": image_tool,
            "codex_web_search": search_tool,
        }.get(name)
    )
    plugin = _plugin(FakeContext(manager=manager))

    plugin._harden_tool_schemas()

    assert image_tool.parameters["required"] == ["prompt"]
    assert image_tool.parameters["additionalProperties"] is False
    assert (
        image_tool.parameters["properties"]["use_reference_images"]["default"] is True
    )
    assert image_tool.parameters["properties"]["animated"]["default"] is False
    assert search_tool.parameters["required"] == ["query"]


def test_registered_image_tool_exposes_animation_flag() -> None:
    tool = llm_tools.get_func("codex_generate_image")
    assert tool is not None
    assert tool.parameters["properties"]["animated"]["type"] == "boolean"


@pytest.mark.asyncio
async def test_oauth_source_autofill_preserves_manual_keys() -> None:
    old_oauth = "oauth-old"
    new_oauth = "oauth-new"
    manual = "manual-token"
    conf = FakeConfig(
        provider_sources=[
            {"id": "empty", "type": "codex_chat_completion", "key": []},
            {"id": "oauth", "type": "codex_chat_completion", "key": [old_oauth]},
            {"id": "manual", "type": "codex_chat_completion", "key": [manual]},
            {
                "id": "mixed",
                "type": "codex_chat_completion",
                "key": [manual, old_oauth],
            },
        ],
        provider=[
            {
                "id": f"model-{source_id}",
                "provider_source_id": source_id,
                "enable": True,
            }
            for source_id in ("empty", "oauth", "manual", "mixed")
        ],
    )
    context = FakeContext()
    context.provider_manager = SimpleNamespace(
        provider_insts=[],
        acm=SimpleNamespace(default_conf=conf),
        reload=AsyncMock(),
        terminate_provider=AsyncMock(),
    )
    plugin = _plugin(context)

    updated = await plugin._reload_oauth_sources(
        {plugin_main.token_fingerprint(old_oauth)},
        oauth_access_token=new_oauth,
    )

    assert updated is True
    sources = {source["id"]: source["key"] for source in conf["provider_sources"]}
    assert sources == {
        "empty": [new_oauth],
        "oauth": [new_oauth],
        "manual": [manual],
        "mixed": [manual],
    }
    reloaded_ids = {
        call.args[0]["id"] for call in context.provider_manager.reload.await_args_list
    }
    assert reloaded_ids == {"model-empty", "model-oauth", "model-mixed"}

    context.provider_manager.reload.reset_mock()
    await plugin._reload_oauth_sources(
        {plugin_main.token_fingerprint(new_oauth)},
    )
    sources = {source["id"]: source["key"] for source in conf["provider_sources"]}
    assert sources == {
        "empty": [],
        "oauth": [],
        "manual": [manual],
        "mixed": [manual],
    }
    reloaded_ids = {
        call.args[0]["id"] for call in context.provider_manager.reload.await_args_list
    }
    assert reloaded_ids == {"model-empty", "model-oauth"}


@pytest.mark.asyncio
async def test_disabled_search_tool_cannot_force_disable_builtin_search(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    conf = FakeConfig(provider_settings={"web_search": True})
    context = FakeContext(conf=conf)
    plugin = _plugin(
        context,
        FakeConfig(enable_search_tool=False, force_codex_web_search=True),
    )

    await plugin._apply_web_search_policy()

    context.deactivate_llm_tool_async.assert_awaited_once_with("codex_web_search")
    assert conf["provider_settings"]["web_search"] is True
    assert not plugin._web_search_marker_path().exists()


@pytest.mark.asyncio
async def test_forced_search_policy_is_restored_on_terminate(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    conf = FakeConfig(provider_settings={"web_search": True})
    context = FakeContext(conf=conf)
    plugin = _plugin(
        context,
        FakeConfig(enable_search_tool=True, force_codex_web_search=True),
    )

    await plugin._apply_web_search_policy()
    assert conf["provider_settings"]["web_search"] is False
    assert plugin._web_search_marker_path().exists()

    await plugin.terminate()

    assert conf["provider_settings"]["web_search"] is True
    assert not plugin._web_search_marker_path().exists()


@pytest.mark.asyncio
async def test_terminate_unregisters_and_stops_codex_provider(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    context = FakeContext()
    instance = plugin_main.ProviderCodex.__new__(plugin_main.ProviderCodex)
    instance.provider_config = {"id": "codex/model"}
    context.provider_manager.provider_insts = [instance]
    plugin = _plugin(context)
    plugin_main._register_codex_provider()

    try:
        await plugin.terminate()
        context.provider_manager.terminate_provider.assert_awaited_once_with(
            "codex/model"
        )
        assert context.provider_manager._codex_plugin_reload_ids == {"codex/model"}
        assert "codex_chat_completion" not in provider_cls_map
    finally:
        plugin_main._register_codex_provider()


@pytest.mark.asyncio
async def test_login_refuses_to_publish_device_code_in_group(monkeypatch) -> None:
    context = FakeContext()
    plugin = _plugin(context)
    start = AsyncMock()
    monkeypatch.setattr(plugin_main, "start_device_auth", start)

    replies = [reply async for reply in plugin.codex_login(FakeEvent(private=False))]

    assert len(replies) == 1
    assert "私聊" in replies[0]
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_citations_are_mapped_to_urls() -> None:
    provider = SimpleNamespace(
        search_web=AsyncMock(
            return_value={
                "content": "答案 citeturn0search7",
                "sources": [
                    {
                        "ref_id": "turn0search7",
                        "url": "https://example.com/source",
                        "title": "Example",
                        "snippet": "",
                    }
                ],
            }
        )
    )
    plugin = _plugin(FakeContext())
    plugin._get_codex_provider = lambda: provider

    result = await plugin.codex_web_search(FakeEvent(), "query")

    assert "[Example](https://example.com/source)" in result
    assert "turn0search7" not in result


def test_generated_images_use_managed_temp_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))

    path = plugin_main.CodexProviderPlugin._save_generated_image(b"png")

    assert path.parent == tmp_path / "data" / "temp" / "astrbot_plugin_codex_provider"
    assert path.read_bytes() == b"png"


@pytest.mark.asyncio
async def test_gif_settings_command_persists_and_updates_runtime(monkeypatch) -> None:
    from astrbot_plugin_codex_provider import codex_source

    settings = codex_source.get_codex_settings()
    monkeypatch.setattr(codex_source, "_PLUGIN_SETTINGS", settings)
    config = FakeConfig(image_quality="high", gif_frames=9, gif_fps=10)
    plugin = _plugin(FakeContext(), config)

    output = [part async for part in plugin.codex_gif_frames(FakeEvent(), "16", "12")]

    assert config["gif_frames"] == settings["gif_frames"] == 16
    assert config["gif_fps"] == settings["gif_fps"] == 12
    assert config["image_quality"] == "high"
    assert config.saved == 1
    assert "16 帧" in output[0] and "12 FPS" in output[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", ["1", "37", "9.5", "invalid"])
async def test_gif_settings_command_rejects_invalid_counts(monkeypatch, count) -> None:
    from astrbot_plugin_codex_provider import codex_source

    settings = codex_source.get_codex_settings()
    monkeypatch.setattr(codex_source, "_PLUGIN_SETTINGS", settings)
    original = dict(settings)
    config = FakeConfig(gif_frames=9, gif_fps=10)
    plugin = _plugin(FakeContext(), config)

    output = [part async for part in plugin.codex_gif_frames(FakeEvent(), count)]

    assert config.saved == 0
    assert config == {"gif_frames": 9, "gif_fps": 10}
    assert settings == original
    assert "❌" in output[0]


@pytest.mark.asyncio
async def test_gif_settings_save_failure_rolls_back(monkeypatch) -> None:
    from astrbot_plugin_codex_provider import codex_source

    settings = codex_source.get_codex_settings()
    monkeypatch.setattr(codex_source, "_PLUGIN_SETTINGS", settings)
    original = dict(settings)
    config = FakeConfig(gif_frames=9, gif_fps=10)
    plugin = _plugin(FakeContext(), config)

    def fail_save():
        raise OSError("not writable")

    monkeypatch.setattr(config, "save_config", fail_save)
    output = [part async for part in plugin.codex_gif_frames(FakeEvent(), "25", "20")]

    assert config == {"gif_frames": 9, "gif_fps": 10}
    assert settings == original
    assert "保存失败" in output[0]
