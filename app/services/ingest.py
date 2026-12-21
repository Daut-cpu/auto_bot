"""Приём объявлений от парсера: идентификация, обновление, реестр, статусы (разделы 9, 11)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AutoDetails,
    Listing,
    ListingRegistry,
    ListingStatus,
    NotifyState,
    PropertyDetails,
    Source,
    UnrecognizedLocation,
    VehicleCatalog,
)
from app.parsers.base import BaseParser, ParseResult, RawListing
from app.processing.normalize import NormalizedListing, normalize
from app.processing.urls import normalize_url, url_hash
from app.services import currency as cur
from app.services import reference
from app.services import settings as st

log = logging.getLogger(__name__)

DETAIL_REFRESH_HOURS = 24
SIGNATURE_RECHECK_DAYS = 7


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class IngestStats:
    found: int = 0
    new: int = 0
    updated: int = 0
    removed: int = 0
    unrecognized_locations: int = 0
    new_listing_ids: list[int] = field(default_factory=list)
    flood_guard: bool = False  # сработал предохранитель массовой рассылки


class _Index:
    """Индексы существующих объявлений и реестра источника для быстрой идентификации."""

    def __init__(self, listings: list[Listing], registry: list[ListingRegistry]):
        self.l_ext = {li.external_id: li for li in listings if li.external_id}
        self.l_url = {li.url_hash: li for li in listings}
        self.l_fp = {li.fingerprint: li for li in listings}
        self.r_ext = {r.external_id: r for r in registry if r.external_id}
        self.r_url = {r.url_hash: r for r in registry}
        self.r_fp = {r.fingerprint: r for r in registry}

    def listing_for(self, ext: str | None, uhash: str, fp: str | None = None) -> Listing | None:
        if ext:
            return self.l_ext.get(ext)
        return self.l_url.get(uhash) or (self.l_fp.get(fp) if fp else None)

    def registry_for(self, ext: str | None, uhash: str, fp: str | None = None) -> ListingRegistry | None:
        if ext:
            return self.r_ext.get(ext)
        return self.r_url.get(uhash) or (self.r_fp.get(fp) if fp else None)

    def add(self, li: Listing | None, reg: ListingRegistry | None) -> None:
        if li is not None:
            if li.external_id:
                self.l_ext[li.external_id] = li
            self.l_url[li.url_hash] = li
            self.l_fp[li.fingerprint] = li
        if reg is not None:
            if reg.external_id:
                self.r_ext[reg.external_id] = reg
            self.r_url[reg.url_hash] = reg
            self.r_fp[reg.fingerprint] = reg


async def load_index(session: AsyncSession, source_id: int) -> _Index:
    listings = (await session.execute(select(Listing).where(Listing.source_id == source_id))).scalars().all()
    registry = (await session.execute(select(ListingRegistry).where(ListingRegistry.source_id == source_id))).scalars().all()
    return _Index(list(listings), list(registry))


def make_need_details(index: _Index, max_age_days: int, now: datetime):
    def need(raw: RawListing) -> bool:
        uhash = url_hash(normalize_url(raw.url))
        li = index.listing_for(raw.external_id, uhash)
        if li is not None:
            checked = li.details_checked_at
            if raw.list_signature:
                # Данные в выдаче изменились → перезагрузить карточку; иначе — редкая сверка раз в 7 дней
                if li.list_signature != raw.list_signature:
                    return True
                return checked is None or checked < now - timedelta(days=SIGNATURE_RECHECK_DAYS)
            return checked is None or checked < now - timedelta(hours=DETAIL_REFRESH_HOURS)
        reg = index.registry_for(raw.external_id, uhash)
        if reg is not None and reg.first_seen_at < now - timedelta(days=max_age_days):
            return False  # контент старше 90 дней не восстанавливаем — только отмечаем в реестре
        return True

    return need


def _apply_details(li: Listing, n: NormalizedListing) -> None:
    if n.auto is not None:
        if li.auto is None:
            li.auto = AutoDetails(**n.auto)
        else:
            for k, v in n.auto.items():
                setattr(li.auto, k, v)
    if n.prop is not None:
        if li.prop is None:
            li.prop = PropertyDetails(**n.prop)
        else:
            for k, v in n.prop.items():
                setattr(li.prop, k, v)


def _fill(li: Listing, n: NormalizedListing) -> None:
    li.url = n.url
    li.url_hash = n.url_hash
    li.fingerprint = n.fingerprint
    li.category = n.category
    li.title = n.title
    li.description = n.description
    li.price_original = n.price_original
    li.currency = n.currency
    li.price_period = n.price_period
    li.location_id = n.location_id
    li.location_raw = n.location_raw
    li.address = n.address
    if n.published_at is not None:
        li.published_at = n.published_at
    if li.photo_urls != n.photo_urls:
        li.photo_urls = n.photo_urls
        li.photo_file_ids = []
    li.content_hash = n.content_hash
    _apply_details(li, n)


async def ingest(
    session: AsyncSession, source: Source, result: ParseResult, index: _Index, now: datetime | None = None,
    notify: bool = True,
) -> IngestStats:
    now = now or utcnow()
    notify_since = now - timedelta(hours=int(await st.get(session, "notify_max_age_hours")))
    stats = IngestStats(found=len(result.listings))
    resolver = await reference.get_resolver(session)
    makes = await reference.known_makes(session)
    max_age = int(await st.get(session, "listing_max_age_days"))
    missed_limit = int(await st.get(session, "missed_passes_to_remove"))
    seen_ids: set[int] = set()
    unrecognized: dict[str, int] = {}
    catalog: set[tuple[str, str]] = set()

    for raw in result.listings:
        try:
            n = normalize(raw, source.id, resolver, makes)
        except Exception as e:  # одно «битое» объявление не ломает проход
            log.warning("normalize failed (%s): %s", source.code, type(e).__name__)
            continue
        li = index.listing_for(n.external_id, n.url_hash, None if n.external_id else n.fingerprint)
        reg = index.registry_for(n.external_id, n.url_hash, None if n.external_id else n.fingerprint)
        if reg is not None:
            reg.last_seen_at = now
            if n.published_at and reg.published_at is None:
                reg.published_at = n.published_at

        if li is not None:
            seen_ids.add(li.id)
            li.last_seen_at = now
            li.missed_passes = 0
            if n.details_loaded or (n.list_signature and n.list_signature == li.list_signature):
                li.list_signature = n.list_signature
            if n.details_loaded:
                li.details_checked_at = now
                if n.content_hash != li.content_hash:
                    _fill(li, n)
                    await cur.convert_listing(session, li)
                    li.updated_at = now
                    stats.updated += 1
                if n.sold and li.status == ListingStatus.ACTIVE:
                    li.status, li.removed_at = ListingStatus.REMOVED, now
                    stats.removed += 1
                elif not n.sold and li.status == ListingStatus.REMOVED:
                    li.status, li.removed_at = ListingStatus.ACTIVE, None  # снова в выдаче — без рассылки
            elif li.status == ListingStatus.REMOVED and not n.sold:
                li.status, li.removed_at = ListingStatus.ACTIVE, None
            if reg is None:
                reg = ListingRegistry(
                    source_id=source.id, external_id=n.external_id, url_hash=n.url_hash, fingerprint=n.fingerprint,
                    first_seen_at=li.first_seen_at, last_seen_at=now, published_at=li.published_at,
                )
                session.add(reg)
                index.add(None, reg)
            continue

        # Новое для контента объявление
        if n.deferred or not n.details_loaded:
            continue  # карточка не загружена — попробуем в следующий проход
        if reg is not None and reg.first_seen_at < now - timedelta(days=max_age):
            continue  # срок хранения контента истёк; в реестре отмечено
        if n.sold:
            if reg is None:
                reg = ListingRegistry(source_id=source.id, external_id=n.external_id, url_hash=n.url_hash,
                                      fingerprint=n.fingerprint, first_seen_at=now, last_seen_at=now, published_at=n.published_at)
                session.add(reg)
                index.add(None, reg)
            continue

        is_new = reg is None
        if is_new:
            reg = ListingRegistry(source_id=source.id, external_id=n.external_id, url_hash=n.url_hash,
                                  fingerprint=n.fingerprint, first_seen_at=now, last_seen_at=now, published_at=n.published_at)
            session.add(reg)
        li = Listing(
            source_id=source.id, external_id=n.external_id, first_seen_at=reg.first_seen_at, last_seen_at=now,
            updated_at=now, details_checked_at=now, status=ListingStatus.ACTIVE, missed_passes=0,
            # Повторно найденное (есть в реестре) и найденное при прогреве — не рассылается как новое.
            # Старое по дате публикации (например, «поднятое» на сайте) — в поиске есть, но не рассылается.
            notify_state=NotifyState.PENDING
            if (notify and is_new and not source.warmup_mode and (n.published_at is None or n.published_at >= notify_since))
            else NotifyState.SKIP,
            photo_urls=[], photo_file_ids=[], list_signature=n.list_signature,
        )
        _fill(li, n)
        if li.published_at is None and reg.published_at is not None:
            li.published_at = reg.published_at
        await cur.convert_listing(session, li)
        session.add(li)
        await session.flush()
        index.add(li, reg)
        seen_ids.add(li.id)
        stats.new += 1 if is_new else 0
        if li.notify_state == NotifyState.PENDING:
            stats.new_listing_ids.append(li.id)
        if n.unrecognized_location:
            unrecognized[n.unrecognized_location[:256]] = unrecognized.get(n.unrecognized_location[:256], 0) + 1
        if n.auto and n.auto.get("make"):
            catalog.add((n.auto["make"][:64], ""))
            if n.auto.get("model"):
                catalog.add((n.auto["make"][:64], n.auto["model"][:64]))

    # карточки 404 / продано
    for gone in result.gone_urls:
        uh = url_hash(normalize_url(gone))
        li = index.l_url.get(uh)
        if li is not None and li.status == ListingStatus.ACTIVE:
            li.status, li.removed_at = ListingStatus.REMOVED, now
            stats.removed += 1

    # перепроверенные карточки ещё на сайте
    for checked in result.checked_urls:
        li = index.l_url.get(url_hash(normalize_url(checked)))
        if li is not None:
            li.details_checked_at = now
            li.last_seen_at = now

    # Не найдено в выдаче N полных проходов подряд → «снято»
    if result.complete:
        for li in index.l_url.values():
            if li.id in seen_ids or li.status != ListingStatus.ACTIVE or li.source_id != source.id:
                continue
            li.missed_passes = (li.missed_passes or 0) + 1
            if li.missed_passes >= missed_limit:
                li.status, li.removed_at = ListingStatus.REMOVED, now
                stats.removed += 1

    for raw_loc, cnt in unrecognized.items():
        stmt = insert(UnrecognizedLocation).values(raw=raw_loc, count=cnt, last_seen_at=now)
        stmt = stmt.on_conflict_do_update(
            index_elements=[UnrecognizedLocation.raw],
            set_={"count": UnrecognizedLocation.count + cnt, "last_seen_at": now},
        )
        await session.execute(stmt)
    stats.unrecognized_locations = sum(unrecognized.values())
    for make, model in catalog:
        await session.execute(insert(VehicleCatalog).values(make=make, model=model).on_conflict_do_nothing())
    await session.flush()
    return stats


async def mark_listing_gone(session: AsyncSession, listing_id: int) -> None:
    await session.execute(
        update(Listing).where(Listing.id == listing_id, Listing.status == ListingStatus.ACTIVE)
        .values(status=ListingStatus.REMOVED, removed_at=utcnow())
    )


async def _flood_guard(session: AsyncSession, total: IngestStats, part: IngestStats, cap: int) -> None:
    """Предохранитель: слишком много «новых» за проход — признак сбоя (сайт отдал старые объявления как новые,
    сбросился прогрев и т. п.). Такие объявления сохраняются, но не рассылаются; админ получает оповещение."""
    pending = len(total.new_listing_ids) + len(part.new_listing_ids)
    if not total.flood_guard and pending <= cap:
        return
    total.flood_guard = True
    ids = total.new_listing_ids + [i for i in part.new_listing_ids if i not in total.new_listing_ids]
    if ids:
        await session.execute(
            update(Listing).where(Listing.id.in_(ids), Listing.notify_state == NotifyState.PENDING)
            .values(notify_state=NotifyState.SKIP)
        )
    total.new_listing_ids.clear()
    part.new_listing_ids.clear()


async def run_parser(session: AsyncSession, source: Source, parser: BaseParser) -> tuple[ParseResult, IngestStats]:
    index = await load_index(session, source.id)
    max_age = int(await st.get(session, "listing_max_age_days"))
    partial = IngestStats()
    cap = int(await st.get(session, "max_new_notify_per_pass"))

    async def save_batch(batch: list[RawListing]) -> None:
        # Промежуточное сохранение: новые/обновлённые объявления видны сразу. «Снято» здесь не считается
        # (complete=False) — это делает только итоговый вызов по полной выдаче.
        part = await ingest(session, source, ParseResult(listings=list(batch), complete=False), index,
                            notify=not partial.flood_guard)
        await _flood_guard(session, partial, part, cap)
        await session.commit()
        partial.new += part.new
        partial.updated += part.updated
        partial.removed += part.removed
        partial.new_listing_ids.extend(part.new_listing_ids)
        partial.unrecognized_locations += part.unrecognized_locations

    parser.on_batch = save_batch
    need = make_need_details(index, max_age, utcnow())

    def is_unchanged(raw: RawListing) -> bool:
        """Объявление уже в базе с теми же данными (или его контент давно удалён по сроку)."""
        uhash = url_hash(normalize_url(raw.url))
        li = index.listing_for(raw.external_id, uhash)
        if li is not None:
            return bool(raw.list_signature) and li.list_signature == raw.list_signature
        return not need(raw)

    parser.is_unchanged = is_unchanged
    if int(parser.config.get("recheck_per_run", 0) or 0) > 0:
        rows = await session.execute(
            select(Listing.url).where(Listing.source_id == source.id, Listing.status == ListingStatus.ACTIVE)
            .order_by(Listing.last_seen_at.asc().nulls_first())
            .limit(int(parser.config["recheck_per_run"]))
        )
        parser.recheck_urls = [u for (u,) in rows.all() if u]
    result = await parser.collect(need)
    stats = await ingest(session, source, result, index, notify=not partial.flood_guard)
    await _flood_guard(session, partial, stats, cap)
    stats.flood_guard = partial.flood_guard
    stats.new += partial.new
    stats.updated += partial.updated
    stats.removed += partial.removed
    stats.new_listing_ids = partial.new_listing_ids + stats.new_listing_ids
    stats.unrecognized_locations += partial.unrecognized_locations
    return result, stats
