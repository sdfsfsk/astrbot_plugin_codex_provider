"""Exercise account-scoped usage, pricing, and ledger retention."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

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
    report = await codex_usage.format_model_usage("alpha", None, since=0)
    model_line = "latest-codex · 4,400 Token · 入 4,000 / 出 400 · 缓存命中 50.0%"
    assert report == [
        model_line + (" · 约 $0.0082" if price_status == 200 else ""),
        "gpt-5.4 · 110 Token · 入 100 / 出 10",
        "no-cache-price · 20 Token",
    ]
    assert usage_store.read_usage("beta") == [("other-model", 9000, 100, 11, 9000)]
    assert await codex_usage.format_model_usage("unrecorded", None, since=0) == []
    assert len(requests) == 1
    await codex_usage.format_model_usage("alpha", None, since=0)
    assert len(requests) == 2


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("today", datetime(2026, 11, 30, 16, tzinfo=timezone.utc)),
        ("7d", datetime(2026, 11, 24, 1, tzinfo=timezone.utc)),
        ("30d", datetime(2026, 11, 1, 1, tzinfo=timezone.utc)),
    ],
)
def test_usage_period_uses_midnight_or_a_rolling_cutoff(monkeypatch, period, expected):
    now = datetime(2026, 12, 1, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(usage_store, "time", lambda: now)
    assert usage_store.usage_cutoff(period, "Asia/Hong_Kong") == expected.timestamp()


def test_pruning_deletes_only_expired_entries_across_accounts(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setattr(usage_store, "time", lambda: 100)
    usage_store.record_usage("alpha", "expired", "old", 10, 0, 1)
    usage_store.record_usage("beta", "expired", "other-old", 10, 0, 1)
    monkeypatch.setattr(usage_store, "time", lambda: 200)
    usage_store.record_usage("alpha", "boundary", "recent", 20, 4, 2)
    assert usage_store.read_usage("alpha", since=200) == [("recent", 20, 4, 2, 20)]
    assert usage_store.prune_usage(200) == 2
    assert usage_store.read_usage("alpha") == [("recent", 20, 4, 2, 20)]
    assert usage_store.read_usage("beta") == []


def test_upgrades_untimed_rows_without_backdating_or_double_counting(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    path = (
        tmp_path / "data/plugin_data/astrbot_plugin_codex_provider/codex_usage.sqlite3"
    )
    path.parent.mkdir(parents=True)
    account_hash = hashlib.sha256(b"alpha").hexdigest()
    response_hash = hashlib.sha256(b"legacy").hexdigest()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE responses (account TEXT NOT NULL, response TEXT NOT NULL, "
            "model TEXT NOT NULL, input_tokens INTEGER NOT NULL, cached_tokens INTEGER, "
            "output_tokens INTEGER NOT NULL, PRIMARY KEY (account, response)) WITHOUT ROWID"
        )
        db.execute(
            "INSERT INTO responses VALUES (?, ?, 'old', 80, 0, 5)",
            (account_hash, response_hash),
        )

    monkeypatch.setattr(usage_store, "time", lambda: 200)
    assert usage_store.prune_usage(100) == 0
    usage_store.record_usage("alpha", "legacy", "old", 80, 0, 5)
    usage_store.record_usage("alpha", "new", "recent", 20, 4, 2)
    assert usage_store.read_usage("alpha", since=100) == [("recent", 20, 4, 2, 20)]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT recorded_at, legacy FROM responses ORDER BY legacy"
        ).fetchall() == [(200, 0), (200, 1)]
    assert usage_store.prune_usage(201) == 2
