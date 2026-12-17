"""Cleanup Service: удаление данных по срокам хранения (разделы 14, 20)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminAuditLog,
    DeletionJournal,
    Listing,
    ListingRegistry,
    ListingStatus,
    Notification,
    ParserRun,
    UnrecognizedLocation,
    User,
    UserStatus,
)
from app.services import accounts
from app.services import settings as st

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def run_cleanup(session: AsyncSession, redis: Redis | None = None, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    cfg = await st.load_all(session, force=True)
    out: dict[str, int] = {}

    # Контент снятых объявлений: 7 дней после снятия
    res = await session.execute(
        delete(Listing).where(
            Listing.status == ListingStatus.REMOVED,
            Listing.removed_at < now - timedelta(days=int(cfg["listing_keep_after_removed_days"])),
        )
    )
    out["listings_removed"] = res.rowcount or 0
    # Контент любых объявлений: не более 90 дней с first_seen_at (уведомления удаляются каскадом)
    res = await session.execute(
        delete(Listing).where(Listing.first_seen_at < now - timedelta(days=int(cfg["listing_max_age_days"])))
    )
    out["listings_expired"] = res.rowcount or 0
    # Реестр идентификаторов: 180 дней с last_seen_at
    res = await session.execute(
        delete(ListingRegistry).where(ListingRegistry.last_seen_at < now - timedelta(days=int(cfg["registry_retention_days"])))
    )
    out["registry"] = res.rowcount or 0

    # Аккаунты, заблокировавшие бота более 180 дней назад — процедура удаления аккаунта
    stale = (
        await session.execute(
            select(User).where(
                User.status == UserStatus.BOT_BLOCKED_BY_USER,
                User.bot_blocked_at < now - timedelta(days=int(cfg["bot_blocked_retention_days"])),
            )
        )
    ).scalars().all()
    for u in stale:
        await accounts.delete_account(session, u, redis)
    out["users_deleted"] = len(stale)

    out["subscriptions_expired"] = await accounts.expire_subscriptions(session)

    res = await session.execute(
        delete(AdminAuditLog).where(AdminAuditLog.created_at < now - timedelta(days=int(cfg["admin_audit_retention_days"])))
    )
    out["audit"] = res.rowcount or 0
    res = await session.execute(delete(DeletionJournal).where(DeletionJournal.deleted_at < now - timedelta(days=7)))
    out["deletion_journal"] = res.rowcount or 0
    res = await session.execute(delete(ParserRun).where(ParserRun.started_at < now - timedelta(days=14)))
    out["parser_runs"] = res.rowcount or 0
    res = await session.execute(delete(UnrecognizedLocation).where(UnrecognizedLocation.last_seen_at < now - timedelta(days=90)))
    out["unrecognized"] = res.rowcount or 0
    # «Зависшие» резервирования первичной выдачи (процесс бота перезапустился) — возвращаем в очередь
    res = await session.execute(
        update(Notification)
        .where(Notification.status == "sending", Notification.created_at < now - timedelta(minutes=15))
        .values(status="pending")
    )
    out["requeued"] = res.rowcount or 0
    # Неотправляемые уведомления не копятся
    res = await session.execute(
        delete(Notification).where(Notification.status == "failed", Notification.created_at < now - timedelta(days=7))
    )
    out["failed_notifications"] = res.rowcount or 0
    log.info("cleanup: %s", out)
    return out
