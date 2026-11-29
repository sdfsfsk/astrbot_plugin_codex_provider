"""Persist Codex token usage by signed-in account and upstream response ID."""

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path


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
    path = Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_codex_provider"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    account_hash = hashlib.sha256(account.encode()).hexdigest()
    response_hash = hashlib.sha256(response_id.encode()).hexdigest()
    with closing(sqlite3.connect(path / "codex_usage.sqlite3", timeout=3)) as db, db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS responses (
                account TEXT NOT NULL,
                response TEXT NOT NULL,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL,
                cached_tokens INTEGER,
                output_tokens INTEGER NOT NULL,
                PRIMARY KEY (account, response)
            ) WITHOUT ROWID
            """
        )
        db.execute(
            """
            INSERT INTO responses VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (account, response) DO NOTHING
            """,
            (
                account_hash,
                response_hash,
                model,
                input_tokens,
                cached_tokens,
                output_tokens,
            ),
        )


def read_usage(account: str) -> list[tuple[str, int, int, int, int]]:
    """Read totals and cache counter coverage for one account.

    Args:
        account: Stable identity used when recording the requests.

    Returns:
        Model, input tokens, cached tokens, output tokens and measured input tokens.
    """
    path = (
        Path(get_astrbot_plugin_data_path()).resolve()
        / "astrbot_plugin_codex_provider"
        / "codex_usage.sqlite3"
    )
    if not path.is_file():
        return []
    account_hash = hashlib.sha256(account.encode()).hexdigest()
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
    ) as db:
        return db.execute(
            """
            SELECT model, SUM(input_tokens), COALESCE(SUM(cached_tokens), 0),
                   SUM(output_tokens),
                   SUM(CASE WHEN cached_tokens IS NULL THEN 0 ELSE input_tokens END)
            FROM responses
            WHERE account = ?
            GROUP BY model
            ORDER BY SUM(input_tokens + output_tokens) DESC, model
            """,
            (account_hash,),
        ).fetchall()
