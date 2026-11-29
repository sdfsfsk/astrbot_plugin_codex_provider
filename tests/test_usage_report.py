"""Exercise the real provider-stat query and pricing fallback."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from astrbot.core.db.po import ProviderStat
from astrbot_plugin_codex_provider import codex_usage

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
    monkeypatch, price_status
) -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(ProviderStat.__table__.create)
        sessions = async_sessionmaker(engine)
        async with sessions() as session:
            for provider, model, uncached, cached, output in [
                ("codex-one", "latest-codex", 1000, 2000, 300),
                ("codex-two", "latest-codex", 1000, 0, 100),
                ("codex-two", "no-cache-price", 0, 0, 20),
                ("other", "latest-codex", 9000, 9000, 0),
                ("codex-one", "no-recorded-tokens", 0, 0, 0),
            ]:
                session.add(
                    ProviderStat(
                        umo="test",
                        provider_id=provider,
                        provider_model=model,
                        token_input_other=uncached,
                        token_input_cached=cached,
                        token_output=output,
                    )
                )
            await session.commit()

        @asynccontextmanager
        async def get_db():
            async with sessions() as session:
                yield session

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
            lambda **kwargs: async_client(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        )
        db = SimpleNamespace(get_db=get_db)
        report = await codex_usage.format_model_usage(
            db, ["codex-one", "codex-two"], None
        )
        assert "latest-codex · 4,400 Token" in report
        assert "输入 4,000 · 输出 400 · 缓存命中 50.0%（2,000 Token）" in report
        assert "no-cache-price · 20 Token · 暂无报价" in report
        assert "no-recorded-tokens" not in report
        if price_status == 200:
            assert "约 $0.0082" in report
        else:
            assert "latest-codex · 4,400 Token · 暂无报价" in report

        await codex_usage.format_model_usage(db, ["codex-one"], None)
        assert len(requests) == 2
    finally:
        await engine.dispose()
