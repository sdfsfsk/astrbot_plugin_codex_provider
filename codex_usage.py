"""Format subscription and recorded model usage for chat replies."""

import asyncio
import re
import sqlite3
from datetime import datetime
from decimal import Decimal

import httpx

from astrbot.api import logger

from .usage_store import read_usage

OPENAI_PRICING_URL = "https://developers.openai.com/api/docs/pricing.md"
_USD_RATE = re.compile(r"\$([0-9]+(?:\.[0-9]+)?)")
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")


def normalize_model_id(value: object) -> str | None:
    """Validate a model ID before using it as a usage or pricing key."""
    return value if isinstance(value, str) and _MODEL_ID.fullmatch(value) else None


def format_reset_credits(summary: dict, details: dict) -> list[str]:
    """Render account-reported reset inventory, eligibility and expiration.

    Args:
        summary: Reset counters from the account's usage response.
        details: Optional reset-card inventory and purchase eligibility.

    Returns:
        Localized reset status lines.
    """
    available = summary.get("available_count")
    if type(available) is not int or available < 0:
        available = details.get("available_count")
    if type(available) is not int or available < 0:
        available = None
    applicable = summary.get("applicable_available_count")
    if available == 0:
        applicable = 0
    if type(applicable) is not int or applicable < 0:
        applicable = None
    if available is not None and applicable is not None and applicable > available:
        applicable = None

    card_status = []
    if available and available > 0:
        card_status.append(f"{available} 张")
    if applicable is not None and card_status:
        card_status.append(f"可用 {applicable} 张")
    cards = details.get("credits")
    if available != 0 and isinstance(cards, list):
        expires = []
        for card in cards:
            if not isinstance(card, dict) or card.get("status") != "available":
                continue
            date = card.get("expires_at")
            if not isinstance(date, str):
                continue
            try:
                if date.endswith("Z"):
                    date = date[:-1] + "+00:00"
                expiry = datetime.fromisoformat(date)
                if expiry.tzinfo is not None and expiry > datetime.now(expiry.tzinfo):
                    expires.append(expiry)
            except (ValueError, OverflowError):
                continue
        if expires:
            card_status.append(f"最早 {min(expires).astimezone():%m-%d %H:%M} 到期")

    lines = ["重置卡 " + " · ".join(card_status)] if card_status else []
    if details.get("immediate_reset_purchase_eligible") is True:
        lines.append("可付费立即重置")
    return lines


def _parse_standard_prices(
    markdown: str,
) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    """Read standard short-context input, cached-input and output rates.

    Args:
        markdown: The public OpenAI API pricing document.

    Returns:
        Text rates per million tokens, keyed by the exact model ID.
    """
    # The official document also publishes batch, fast and multimodal tables.
    section = markdown.partition("### Standard pricing data\n")[2].split("\n### ", 1)[0]
    prices = {}
    columns = None
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[0] == "Model":
            columns = None
            header = [cell.lower() for cell in cells]
            for prefix in ("short context ", ""):
                needed = [
                    prefix + field for field in ("input", "cached input", "output")
                ]
                if all(field in header for field in needed):
                    columns = [header.index(field) for field in needed]
                    break
            continue
        if columns is None or len(cells) <= max(columns):
            continue
        model = normalize_model_id(cells[0].split(" (", 1)[0])
        if model is None:
            continue
        input_price, cached_price, output_price = (
            _USD_RATE.fullmatch(cells[column]) for column in columns
        )
        if input_price and cached_price and output_price:
            prices[model] = (
                Decimal(input_price[1]),
                Decimal(cached_price[1]),
                Decimal(output_price[1]),
            )
    return prices


async def _fetch_prices(
    proxy: str | None,
) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    """Read public API prices without sending account information."""
    try:
        async with httpx.AsyncClient(
            proxy=proxy, timeout=6, follow_redirects=False
        ) as client:
            response = await client.get(OPENAI_PRICING_URL)
            response.raise_for_status()
            prices = _parse_standard_prices(response.text)
        if not prices:
            logger.warning(
                "[Codex] Standard API prices missing from the public catalog."
            )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        logger.warning("[Codex] Public pricing lookup failed (%s).", type(exc).__name__)
        return {}
    return prices


async def format_model_usage(
    account: str, proxy: str | None, *, since: int
) -> list[str]:
    """Format the recorded models for one Codex account.

    Args:
        account: The signed-in account whose usage is being queried.
        proxy: Optional proxy for the public pricing request.
        since: Inclusive start of the selected usage window.

    Returns:
        One compact line per used model, or an empty list for a new account.
    """
    try:
        rows = await asyncio.to_thread(read_usage, account, since=since)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[Codex] Usage ledger read failed (%s).", type(exc).__name__)
        return ["用量记录暂无法读取"]
    if not rows:
        return []

    prices = await _fetch_prices(proxy)
    lines = []
    for model_id, input_tokens, input_cached, output_tokens, measured_input in rows:
        fields = [f"{model_id} · {input_tokens + output_tokens:,} Token"]
        if input_tokens and output_tokens:
            fields.append(f"入 {input_tokens:,} / 出 {output_tokens:,}")
        if measured_input:
            rate_label = (
                "缓存命中" if measured_input == input_tokens else "已知缓存命中"
            )
            fields.append(f"{rate_label} {input_cached / measured_input:.1%}")
        price = prices.get(model_id)
        if price is not None and measured_input == input_tokens:
            input_price, cached_price, output_price = price
            usd = (
                (input_tokens - input_cached) * input_price
                + input_cached * cached_price
                + output_tokens * output_price
            ) / 1_000_000
            fields.append(
                f"约 ${usd:,.4f}"
                if usd >= Decimal("0.0001") or not usd
                else "低于 $0.0001"
            )
        lines.append(" · ".join(fields))
    return lines
