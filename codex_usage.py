"""Format Codex reset status and AstrBot's recorded chat usage."""

import re
from datetime import datetime
from decimal import Decimal

import httpx
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import col, select

from astrbot import logger
from astrbot.core.db import BaseDatabase

OPENAI_PRICING_URL = "https://developers.openai.com/api/docs/pricing.md"
_USD_RATE = re.compile(r"\$([0-9]+(?:\.[0-9]+)?)")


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

    lines = [
        f"重置卡库存：{available} 张"
        if available is not None
        else "重置卡库存：暂无法查询",
        f"当前可用重置卡：{applicable} 张"
        if applicable is not None
        else "当前可用重置卡：暂无法查询",
    ]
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
            lines.append(f"重置卡最近到期：{min(expires).astimezone():%Y-%m-%d %H:%M}")

    paid = details.get("immediate_reset_purchase_eligible")
    status = "可用" if paid is True else "不可用" if paid is False else "暂无法查询"
    lines.append(f"付费立即重置：{status}")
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
        model = cells[0].split(" (", 1)[0]
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", model):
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


async def format_model_usage(
    db: BaseDatabase, provider_ids: list[str], proxy: str | None
) -> str:
    """Summarize the locally recorded Codex chat tokens by configured model.

    Args:
        db: AstrBot database containing its existing provider statistics.
        provider_ids: IDs of the configured Codex providers.
        proxy: Optional provider proxy for the public OpenAI price catalog.

    Returns:
        Chat statistics and standard API cost estimates in USD.
    """
    # Import at query time so older AstrBot builds can still report live quotas.
    heading = "本机 Codex 对话用量（AstrBot 累计）"
    if not provider_ids:
        return f"{heading}\n暂无已记录的对话用量"
    try:
        from astrbot.core.db.po import ProviderStat
    except ImportError:
        return f"{heading}\n当前 AstrBot 版本未提供用量统计"

    uncached = col(ProviderStat.token_input_other)
    cached = col(ProviderStat.token_input_cached)
    output = col(ProviderStat.token_output)
    model = col(ProviderStat.provider_model)
    total = uncached + cached + output
    try:
        async with db.get_db() as session:
            result = await session.execute(
                select(model, func.sum(uncached), func.sum(cached), func.sum(output))
                .where(
                    col(ProviderStat.provider_id).in_(provider_ids),
                    total > 0,
                    uncached >= 0,
                    cached >= 0,
                    output >= 0,
                )
                .group_by(model)
                .order_by(func.sum(total).desc(), model)
            )
            rows = result.all()
    except SQLAlchemyError as exc:
        logger.warning("[Codex] Local usage query failed (%s).", type(exc).__name__)
        return f"{heading}\n暂无法读取对话用量"
    if not rows:
        return f"{heading}\n暂无已记录的对话用量"

    prices = {}
    try:
        # The pricing request carries no account headers or model history.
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

    lines = [heading, "美元为 OpenAI 当前 API 标准短上下文等效费用（估算）"]
    for model_id, input_other, input_cached, output_tokens in rows:
        input_tokens = input_other + input_cached
        rate = f"{input_cached / input_tokens:.1%}" if input_tokens else "—"
        price = prices.get(model_id)
        cost = "暂无报价"
        if price is not None:
            input_price, cached_price, output_price = price
            usd = (
                input_other * input_price
                + input_cached * cached_price
                + output_tokens * output_price
            ) / 1_000_000
            cost = (
                f"约 ${usd:,.4f}"
                if usd >= Decimal("0.0001") or not usd
                else "< $0.0001"
            )
        lines.append(
            f"{model_id or '未知模型'} · {input_tokens + output_tokens:,} Token · {cost}\n"
            f"输入 {input_tokens:,} · 输出 {output_tokens:,} · "
            f"缓存命中 {rate}（{input_cached:,} Token）"
        )
    return "\n".join(lines)
