"""Сопоставление новых объявлений с фильтрами и первичный поиск по базе (раздел 8)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Filter,
    Listing,
    ListingStatus,
    Notification,
    NotificationStatus,
    NotifyState,
    User,
    UserStatus,
)
from app.services import reference
from app.services.matching import ListingView, freshness_since, matches


async def match_pending(session: AsyncSession, batch: int = 500) -> tuple[int, int]:
    """Создаёт записи уведомлений (pending) для новых объявлений.
    Возвращает (обработано объявлений, создано уведомлений)."""
    listings = (
        await session.execute(
            select(Listing)
            .where(Listing.notify_state == NotifyState.PENDING)
            .order_by(Listing.id)
            .limit(batch)
            .with_for_update(of=Listing, skip_locked=True)
        )
    ).scalars().all()
    if not listings:
        return 0, 0
    categories = {li.category for li in listings}
    rows = (
        await session.execute(
            select(Filter.id, Filter.user_id, Filter.category, Filter.params)
            .join(User, User.id == Filter.user_id)
            .where(
                Filter.enabled.is_(True),
                Filter.category.in_(categories),
                User.status == UserStatus.ACTIVE,
                User.notifications_enabled.is_(True),
            )
            .order_by(Filter.id)
        )
    ).all()
    resolver = await reference.get_resolver(session)
    created = 0
    for li in listings:
        if li.status == ListingStatus.ACTIVE:
            lv = ListingView.from_listing(li)
            users_done: set[int] = set()
            for fid, uid, cat, params in rows:
                if uid in users_done:
                    continue  # одно объявление — одному пользователю один раз
                if matches(params or {}, cat, lv, resolver.expand):
                    users_done.add(uid)
                    res = await session.execute(
                        insert(Notification)
                        .values(user_id=uid, listing_id=li.id, filter_id=fid, status=NotificationStatus.PENDING)
                        .on_conflict_do_nothing(constraint="uq_notification_user_listing")
                        .returning(Notification.id)
                    )
                    created += 1 if res.scalar_one_or_none() is not None else 0
        li.notify_state = NotifyState.DONE
    return len(listings), created


async def find_unsent_matches(session: AsyncSession, flt: Filter) -> list[Listing]:
    """Активные объявления по фильтру, ещё не отправленные (и не стоящие в очереди) пользователю.
    Отсортированы: сначала самые свежие."""
    q = select(Listing).where(Listing.category == flt.category, Listing.status == ListingStatus.ACTIVE)
    since = freshness_since((flt.params or {}).get("freshness"))
    if since is not None:
        # грубый предфильтр по дате; точная проверка — в matches()
        q = q.where((Listing.published_at >= since) | ((Listing.published_at.is_(None)) & (Listing.first_seen_at >= since)))
    already = select(Notification.listing_id).where(Notification.user_id == flt.user_id)
    q = q.where(Listing.id.not_in(already))
    listings = (await session.execute(q)).scalars().all()
    resolver = await reference.get_resolver(session)
    now = datetime.now(timezone.utc)
    result = [li for li in listings if matches(flt.params or {}, flt.category, ListingView.from_listing(li), resolver.expand, now)]
    result.sort(key=lambda li: li.effective_date, reverse=True)
    return result


async def reserve_notifications(session: AsyncSession, user_id: int, filter_id: int, listings: list[Listing]) -> list[Listing]:
    """Резервирует отправку (уникальный ключ «пользователь + объявление»). Возвращает то, что удалось зарезервировать."""
    reserved: list[Listing] = []
    for li in listings:
        res = await session.execute(
            insert(Notification)
            .values(user_id=user_id, listing_id=li.id, filter_id=filter_id, status="sending")
            .on_conflict_do_nothing(constraint="uq_notification_user_listing")
            .returning(Notification.id)
        )
        if res.scalar_one_or_none() is not None:
            reserved.append(li)
    return reserved
