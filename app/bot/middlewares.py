"""Middleware: сессия БД, загрузка пользователя/проверка блокировки, анти-абьюз лимиты (8.1)."""
from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import texts
from app.db.models import UserStatus
from app.privacy import uid_hash
from app.services import accounts
from app.services import settings as st

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


async def _reply(event: TelegramObject, text: str) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer(text, show_alert=True)
    elif isinstance(event, Message):
        await event.answer(text)


class DbSessionMiddleware(BaseMiddleware):
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        self.sessionmaker = sessionmaker

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        async with self.sessionmaker() as session:
            data["session"] = session
            result = await handler(event, data)
            await session.commit()
            return result


class RateLimitMiddleware(BaseMiddleware):
    """Не более N действий в минуту на пользователя; ограничение длины текстового ввода."""

    def __init__(self, redis: Redis):
        self.redis = redis

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        session: AsyncSession = data["session"]
        admin = accounts.is_admin(user.id)
        limit = int(await st.get(session, "actions_per_minute"))
        if not admin:
            key = f"rl:{uid_hash(user.id)}:{int(time.time() // 60)}"
            count = await self.redis.incr(key)
            if count == 1:
                await self.redis.expire(key, 70)
            if count > limit:
                if count == limit + 1 or isinstance(event, CallbackQuery):
                    await _reply(event, texts.TOO_OFTEN)
                return None
        if isinstance(event, Message) and event.text:
            max_len = 300 if admin else int(await st.get(session, "max_text_input"))
            if len(event.text) > max_len:
                await event.answer(texts.TOO_LONG)
                return None
        return await handler(event, data)


class UserMiddleware(BaseMiddleware):
    """Загружает пользователя. Без регистрации доступна только /start; заблокированным — отказ."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None:
            return None
        # Только Telegram ID — никаких username/имени (раздел 15).
        session: AsyncSession = data["session"]
        user = await accounts.get_user(session, tg_user.id)
        is_admin = accounts.is_admin(tg_user.id)
        data["user"] = user
        data["is_admin"] = is_admin
        is_start = isinstance(event, Message) and (event.text or "").startswith("/start")
        if user is None and not is_start:
            await _reply(event, texts.NEED_START)
            return None
        if user is not None and user.status == UserStatus.BLOCKED_BY_ADMIN and not is_admin:
            await _reply(event, texts.BLOCKED)
            return None
        return await handler(event, data)
