"""Currency Service: курсы и пересчёт в рубли (раздел 12)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ExchangeRate, Listing, ListingStatus
from app.services import settings as st

log = logging.getLogger(__name__)
SUPPORTED = ("USD", "EUR")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def fetch_rates(session: AsyncSession, client: httpx.AsyncClient | None = None) -> dict[str, Decimal]:
    url = await st.get(session, "currency_source_url")
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if own:
            await client.aclose()
    rates: dict[str, Decimal] = {}
    valute = data.get("Valute") or {}
    for code in SUPPORTED:
        v = valute.get(code)
        if v and v.get("Value") and v.get("Nominal"):
            rate = Decimal(str(v["Value"])) / Decimal(str(v["Nominal"]))
            if Decimal("0.01") < rate < Decimal("100000"):
                rates[code] = rate
    if not rates:
        raise ValueError("currency source returned no rates")
    now = utcnow()
    for code, rate in rates.items():
        session.add(ExchangeRate(currency=code, rate_to_rub=rate, fetched_at=now, source=url[:256]))
    # курсы — не ПД; держим историю 30 дней
    await session.execute(delete(ExchangeRate).where(ExchangeRate.fetched_at < now - timedelta(days=30)))
    return rates


async def get_rate(session: AsyncSession, currency: str | None) -> tuple[Decimal, datetime] | None:
    if currency is None:
        return None
    if currency == "RUB":
        return Decimal(1), utcnow()
    max_age = await st.get(session, "currency_max_age_days")
    row = (
        await session.execute(
            select(ExchangeRate)
            .where(ExchangeRate.currency == currency, ExchangeRate.fetched_at >= utcnow() - timedelta(days=max_age))
            .order_by(ExchangeRate.fetched_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return row.rate_to_rub, row.fetched_at


async def convert_listing(session: AsyncSession, li: Listing) -> None:
    """Пересчитывает price_rub. Нет курса → price_rub = None (не проходит ценовой фильтр)."""
    if li.price_original is None or li.currency is None:
        li.price_rub, li.rate_used, li.rate_fetched_at = None, None, None
        return
    if li.currency == "RUB":
        li.price_rub, li.rate_used, li.rate_fetched_at = li.price_original, None, None
        return
    r = await get_rate(session, li.currency)
    if r is None:
        li.price_rub, li.rate_used, li.rate_fetched_at = None, None, None
        return
    rate, fetched = r
    li.price_rub = (li.price_original * rate).quantize(Decimal("1"))
    li.rate_used, li.rate_fetched_at = rate, fetched


async def recalc_foreign_prices(session: AsyncSession) -> int:
    """Ежедневный пересчёт. Изменение рублёвой цены из-за курса не вызывает уведомлений."""
    rows = (
        await session.execute(
            select(Listing).where(Listing.currency.in_(SUPPORTED), Listing.status == ListingStatus.ACTIVE)
        )
    ).scalars().all()
    for li in rows:
        await convert_listing(session, li)
    return len(rows)
