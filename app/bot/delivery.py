"""Первичная выдача по фильтру: до N объявлений, далее «Показать ещё (N)» (раздел 8)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.callbacks import FL
from app.bot.keyboards import kb
from app.db.models import Filter, Notification, User, UserStatus
from app.privacy import uid_hash
from app.services import settings as st
from app.services.dispatch import find_unsent_matches, reserve_notifications
from app.services.notifier import Notifier

log = logging.getLogger(__name__)
_tasks: set[asyncio.Task] = set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def can_run_initial_search(session: AsyncSession, flt: Filter) -> tuple[bool, int]:
    """Анти-абьюз: первичный поиск по фильтру не чаще 1 раза в N секунд."""
    cooldown = int(await st.get(session, "initial_search_cooldown_sec"))
    if flt.last_initial_search_at and utcnow() - flt.last_initial_search_at < timedelta(seconds=cooldown):
        left = cooldown - int((utcnow() - flt.last_initial_search_at).total_seconds())
        return False, max(left, 1)
    flt.last_initial_search_at = utcnow()
    return True, 0


async def deliver_batch(
    bot: Bot, notifier: Notifier, sm: async_sessionmaker[AsyncSession], redis: Redis,
    user_id: int, chat_id: int, filter_id: int, first: bool,
) -> None:
    lock_key = f"isr:{uid_hash(chat_id)}:{filter_id}"
    if not await redis.set(lock_key, "1", nx=True, ex=300):
        return  # уже идёт выдача по этому фильтру
    try:
        async with sm() as s:
            flt = await s.get(Filter, filter_id)
            user = await s.get(User, user_id)
            if flt is None or user is None or flt.user_id != user_id or user.status != UserStatus.ACTIVE:
                return
            batch = int(await st.get(s, "initial_batch_size"))
            found = await find_unsent_matches(s, flt)
            to_send = found[:batch]
            remaining = len(found) - len(to_send)
            reserved = await reserve_notifications(s, user_id, flt.id, to_send)
            await s.commit()
            if not found:
                if first:
                    await bot.send_message(chat_id, "Подходящих активных объявлений в базе пока нет. Новые объявления придут автоматически.")
                else:
                    await bot.send_message(chat_id, "Больше подходящих объявлений нет.")
                return
            for li in reserved:
                notif = (
                    await s.execute(select(Notification).where(Notification.user_id == user_id, Notification.listing_id == li.id))
                ).scalar_one_or_none()
                if notif is None:
                    continue
                await notifier.deliver(s, notif, user, li)
                await s.commit()
                await s.refresh(user)
                if user.status != UserStatus.ACTIVE:
                    return
            if remaining > 0:
                await bot.send_message(
                    chat_id,
                    f"Показано {len(reserved)}. Есть ещё подходящие объявления.",
                    reply_markup=kb([[(f"Показать ещё ({remaining})", FL(a="more", id=filter_id).pack())]]),
                )
    except Exception:
        log.exception("initial delivery failed")
    finally:
        await redis.delete(lock_key)


def spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
