"""Persist Codex token usage by signed-in account and upstream response ID."""

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from datetime import time as day_time
from pathlib import Path
from time import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path


def usage_cutoff(period: str, timezone_name: str | None) -> int:
    """Calculate the inclusive start of the configured usage window.

    Args:
        period: Today or a rolling 7- or 30-day window.
        timezone_name: AstrBot's time zone for the calendar-day window.

    Returns:
        Unix time in seconds.
    """
    now = time()
    if period != "today":
        days = 7 if period == "7d" else 30
        return int(now) - days * 86400

    try:
        tz = ZoneInfo(timezone_name) if timezone_name else None
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        tz = None
    today = datetime.fromtimestamp(now, tz=tz).date()
    return int(datetime.combine(today, day_time.min, tzinfo=tz).timestamp())


@contextmanager
def _usage_db(*, create: bool = False) -> Iterator[sqlite3.Connection | None]:
    """Open the plugin ledger and transactionally upgrade untimed records.

    Args:
        create: Create a ledger if none exists.

    Yields:
        The initialized database connection, if a ledger exists.
    """
    path = (
        Path(get_astrbot_plugin_data_path())
        / "astrbot_plugin_codex_provider"
        / "codex_usage.sqlite3"
    )
    if create:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    elif not path.is_file():
        yield None
        return

    with closing(sqlite3.connect(path, timeout=3)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise sqlite3.DatabaseError("Unsupported Codex usage ledger version")
        if version == 0:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """
                    CREATE TABLE IF NOT EXISTS responses (
                        account TEXT NOT NULL,
                        response TEXT NOT NULL,
                        model TEXT NOT NULL,
                        input_tokens INTEGER NOT NULL,
                        cached_tokens INTEGER,
                        output_tokens INTEGER NOT NULL,
                        recorded_at INTEGER NOT NULL,
                        legacy INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (account, response)
                    ) WITHOUT ROWID
                    """
                )
                columns = {
                    column[1] for column in db.execute("PRAGMA table_info(responses)")
                }
                if "recorded_at" not in columns:
                    db.execute(
                        "ALTER TABLE responses ADD COLUMN recorded_at INTEGER NOT NULL DEFAULT 0"
                    )
                    db.execute(
                        "ALTER TABLE responses ADD COLUMN legacy INTEGER NOT NULL DEFAULT 0"
                    )
                    # Untimed entries age from migration and stay out of dated reports.
                    db.execute(
                        "UPDATE responses SET recorded_at = ?, legacy = 1",
                        (int(time()),),
                    )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS responses_recorded_at ON responses (recorded_at)"
                )
                db.execute("PRAGMA user_version = 1")
        yield db


def record_usage(
    account: str,
    response_id: str,
    model: str,
    input_tokens: int,
    cached_tokens: int | None,
    output_tokens: int,
) -> None:
    """Insert one metered response, ignoring duplicate terminal events.

    Args:
        account: Stable identity of the account that sent the request.
        response_id: Response identifier from Codex.
        model: Model returned by Codex or sent with this request.
        input_tokens: All input tokens, including cache hits.
        cached_tokens: Cache hits reported by Codex, if present.
        output_tokens: All output tokens, including reasoning.
    """
    recorded_at = int(time())
    account_hash = hashlib.sha256(account.encode()).hexdigest()
    response_hash = hashlib.sha256(response_id.encode()).hexdigest()
    with _usage_db(create=True) as db:
        assert db is not None
        with db:
            db.execute(
                """
                INSERT INTO responses (
                    account, response, model, input_tokens, cached_tokens, output_tokens, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (account, response) DO NOTHING
                """,
                (
                    account_hash,
                    response_hash,
                    model,
                    input_tokens,
                    cached_tokens,
                    output_tokens,
                    recorded_at,
                ),
            )


def read_usage(account: str, *, since: int = 0) -> list[tuple[str, int, int, int, int]]:
    """Read totals and cache counter coverage for one account.

    Args:
        account: Stable identity used when recording the requests.
        since: Inclusive Unix timestamp for the selected window.

    Returns:
        Model, input tokens, cached tokens, output tokens and measured input tokens.
    """
    account_hash = hashlib.sha256(account.encode()).hexdigest()
    with _usage_db() as db:
        if db is None:
            return []
        return db.execute(
            """
            SELECT model, SUM(input_tokens), COALESCE(SUM(cached_tokens), 0),
                   SUM(output_tokens),
                   SUM(CASE WHEN cached_tokens IS NULL THEN 0 ELSE input_tokens END)
            FROM responses
            WHERE account = ? AND legacy = 0 AND recorded_at >= ?
            GROUP BY model
            ORDER BY SUM(input_tokens + output_tokens) DESC, model
            """,
            (account_hash, since),
        ).fetchall()


def prune_usage(cutoff: int) -> int:
    """Delete expired records from the plugin ledger across all accounts.

    Args:
        cutoff: Oldest Unix timestamp to retain.

    Returns:
        Number of expired records deleted.
    """
    with _usage_db() as db:
        if db is None:
            return 0
        with db:
            return db.execute(
                "DELETE FROM responses WHERE recorded_at < ?", (cutoff,)
            ).rowcount
