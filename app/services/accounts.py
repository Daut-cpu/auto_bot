"""Аккаунты, роли, подписки и удаление аккаунта (разделы 3, 15.4)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import DeletionJournal, Role, Subscription, User, UserStatus
from app.privacy import uid_hash

SUBSCRIPTION_PLANS = (1, 3, 6, 12)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def is_admin(telegram_id: int) -> bool:
    admin = get_settings().admin_telegram_id
    return bool(admin) and telegram_id == admin


async def get_user(session: AsyncSession, telegram_id: int) -> User | None:
    return (await session.execute(select(User).where(User.telegram_id == telegram_id))).scalar_one_or_none()


async def register(session: AsyncSession, telegram_id: int) -> tuple[User, bool]:
    """Регистрация при /start. Повторный запуск не создаёт дубликат (on conflict do nothing)."""
    res = await session.execute(
        insert(User).values(telegram_id=telegram_id, role=Role.FREE, status=UserStatus.ACTIVE)
        .on_conflict_do_nothing(index_elements=[User.telegram_id])
        .returning(User.id)
    )
    created = res.scalar_one_or_none() is not None
    user = await get_user(session, telegram_id)
    assert user is not None
    if user.status == UserStatus.BOT_BLOCKED_BY_USER:
        user.status = UserStatus.ACTIVE
        user.bot_blocked_at = None
    return user, created


async def active_subscription(session: AsyncSession, user_id: int) -> Subscription | None:
    now = utcnow()
    return (
        await session.execute(
            select(Subscription)
            .where(
                Subscription.user_id == user_id,
                Subscription.status == "active",
                (Subscription.ends_at.is_(None)) | (Subscription.ends_at > now),
            )
            .order_by(Subscription.starts_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def grant_premium(session: AsyncSession, user: User, months: int | None) -> Subscription:
    """Ручное назначение PREMIUM администратором (платежей в MVP нет)."""
    await session.execute(
        update(Subscription).where(Subscription.user_id == user.id, Subscription.status == "active").values(status="cancelled")
    )
    now = utcnow()
    sub = Subscription(
        user_id=user.id, plan_months=months, status="active", starts_at=now,
        ends_at=now + timedelta(days=30 * months) if months else None, granted_manually=True,
    )
    session.add(sub)
    user.role = Role.PREMIUM
    return sub


async def revoke_premium(session: AsyncSession, user: User) -> None:
    await session.execute(
        update(Subscription).where(Subscription.user_id == user.id, Subscription.status == "active").values(status="cancelled")
    )
    user.role = Role.FREE


async def expire_subscriptions(session: AsyncSession) -> int:
    now = utcnow()
    res = await session.execute(
        update(Subscription).where(Subscription.status == "active", Subscription.ends_at.is_not(None), Subscription.ends_at <= now)
        .values(status="expired").returning(Subscription.user_id)
    )
    user_ids = {r for (r,) in res.all()}
    n = 0
    for uid in user_ids:
        if await active_subscription(session, uid) is None:
            await session.execute(update(User).where(User.id == uid).values(role=Role.FREE))
            n += 1
    return n


async def purge_redis(redis: Redis | None, telegram_id: int) -> None:
    if redis is None:
        return
    patterns = [f"fsm:*:{telegram_id}:{telegram_id}*", f"fsm:*:{telegram_id}:*", f"rl:{uid_hash(telegram_id)}*", f"isr:{uid_hash(telegram_id)}*"]
    for pat in patterns:
        async for key in redis.scan_iter(match=pat, count=500):
            await redis.delete(key)


async def delete_account(session: AsyncSession, user: User, redis: Redis | None = None) -> None:
    """Удаляет пользователя, фильтры, уведомления, подписки (каскад), чистит Redis, пишет журнал удалений."""
    tid = user.telegram_id
    session.add(DeletionJournal(telegram_id_hash=uid_hash(tid)))
    await session.execute(delete(User).where(User.id == user.id))
    await session.flush()
    await purge_redis(redis, tid)


async def apply_deletion_journal(session: AsyncSession) -> int:
    """Повторно применяет журнал удалений (после восстановления из резервной копии)."""
    hashes = set((await session.execute(select(DeletionJournal.telegram_id_hash))).scalars().all())
    if not hashes:
        return 0
    n = 0
    for uid, tid in (await session.execute(select(User.id, User.telegram_id))).all():
        if uid_hash(tid) in hashes:
            await session.execute(delete(User).where(User.id == uid))
            n += 1
    return n
