"""Notification Service: очередь и надёжная отправка в Telegram (раздел 13)."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, LinkPreviewOptions
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Listing, ListingStatus, Notification, NotificationStatus, User, UserStatus
from app.processing.urls import is_safe_source_url
from app.services import reference
from app.services import settings as st
from app.services.cards import CAPTION_LIMIT, MESSAGE_LIMIT, build_card, card_photos

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UserBlockedBot(Exception):
    pass


class RetryableError(Exception):
    pass


class RateLimiter:
    """Глобальный лимит (сообщ./сек) и минимальный интервал на один чат."""

    def __init__(self, global_rate: int = 25, per_chat_interval: float = 1.05):
        self.global_rate = global_rate
        self.per_chat_interval = per_chat_interval
        self._times: list[float] = []
        self._chat_last: dict[int, float] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, chat_id: int, weight: int = 1) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                self._times = [t for t in self._times if now - t < 1.0]
                chat_wait = self.per_chat_interval * weight - (now - self._chat_last.get(chat_id, 0.0))
                global_ok = len(self._times) + weight <= max(self.global_rate, weight)
                if chat_wait <= 0 and global_ok:
                    self._times.extend([now] * weight)
                    self._chat_last[chat_id] = now
                    if len(self._chat_last) > 10000:
                        self._chat_last = {k: v for k, v in self._chat_last.items() if now - v < 60}
                    return
                wait = max(chat_wait, 0.05 if not global_ok else 0)
            await asyncio.sleep(max(wait, 0.02))


@dataclass
class SendOutcome:
    without_photo: bool = False
    file_ids: list[str] = field(default_factory=list)


_PHOTO_ERRORS = (
    "wrong file identifier", "failed to get http url content", "wrong type of the web page content",
    "photo_invalid", "webpage_curl_failed", "webpage_media_empty", "image_process_failed",
    "group send failed", "wrong remote file", "file is too big", "media_empty", "photo_",
)


class Notifier:
    def __init__(self, bot: Bot, sessionmaker: async_sessionmaker[AsyncSession], limiter: RateLimiter | None = None):
        self.bot = bot
        self.sessionmaker = sessionmaker
        self.limiter = limiter or RateLimiter()
        self.stats = {"sent": 0, "errors": 0, "without_photo": 0}

    async def _call(self, chat_id: int, weight: int, factory):
        for _ in range(4):
            await self.limiter.acquire(chat_id, weight)
            try:
                return await factory()
            except TelegramRetryAfter as e:
                await asyncio.sleep(min(e.retry_after, 60) + 0.5)
            except TelegramForbiddenError as e:
                raise UserBlockedBot() from e
            except (TelegramNetworkError, TelegramServerError) as e:
                raise RetryableError(type(e).__name__) from e
        raise RetryableError("retry_after exhausted")

    async def send_listing(self, chat_id: int, li: Listing, session: AsyncSession) -> SendOutcome:
        resolver = await reference.get_resolver(session)
        max_photos = int(await st.get(session, "photos_per_listing"))
        photos = card_photos(li, max_photos)
        cached = list(li.photo_file_ids or [])
        media = cached if cached and len(cached) == len(photos) else photos
        kb = None
        if is_safe_source_url(li.url, list(li.source.domains or [])):
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔗 Открыть оригинал", url=li.url)]])
        out = SendOutcome()
        if media:
            caption = build_card(li, resolver, CAPTION_LIMIT)
            try:
                if len(media) == 1:
                    msg = await self._call(chat_id, 1, lambda: self.bot.send_photo(
                        chat_id, media[0], caption=caption, parse_mode="HTML", reply_markup=kb))
                    out.file_ids = [msg.photo[-1].file_id] if msg.photo else []
                else:
                    group = [InputMediaPhoto(media=m, caption=caption if i == 0 else None, parse_mode="HTML") for i, m in enumerate(media)]
                    msgs = await self._call(chat_id, len(group), lambda: self.bot.send_media_group(chat_id, group))
                    out.file_ids = [m.photo[-1].file_id for m in msgs if m.photo]
                if len(out.file_ids) != len(media):
                    out.file_ids = []
                return out
            except TelegramBadRequest as e:
                if not any(x in str(e).lower() for x in _PHOTO_ERRORS):
                    raise
                log.info("photo send failed, fallback to text: %s", str(e)[:80])
                out.without_photo = True
                out.file_ids = []
        else:
            out.without_photo = bool(li.photo_urls)
        text = build_card(li, resolver, MESSAGE_LIMIT)
        await self._call(chat_id, 1, lambda: self.bot.send_message(
            chat_id, text, parse_mode="HTML", reply_markup=kb, link_preview_options=NO_PREVIEW))
        return out

    async def _mark_user_blocked(self, session: AsyncSession, user_id: int) -> None:
        await session.execute(
            update(User).where(User.id == user_id)
            .values(status=UserStatus.BOT_BLOCKED_BY_USER, bot_blocked_at=utcnow())
        )
        await session.execute(
            delete(Notification).where(Notification.user_id == user_id, Notification.status != NotificationStatus.SENT)
        )

    async def deliver(self, session: AsyncSession, notif: Notification, user: User, li: Listing) -> bool:
        """Отправляет одно уведомление и обновляет его статус. True — отправлено."""
        try:
            out = await self.send_listing(user.telegram_id, li, session)
        except UserBlockedBot:
            await self._mark_user_blocked(session, user.id)
            return False
        except (RetryableError, TelegramBadRequest) as e:
            notif.attempts += 1
            notif.error_code = type(e).__name__[:64]
            if isinstance(e, TelegramBadRequest) or notif.attempts >= MAX_ATTEMPTS:
                notif.status = NotificationStatus.FAILED
            else:
                notif.status = NotificationStatus.PENDING
                notif.next_attempt_at = utcnow() + timedelta(seconds=15 * 2 ** notif.attempts)
            self.stats["errors"] += 1
            return False
        notif.status = NotificationStatus.SENT
        notif.sent_at = utcnow()
        notif.without_photo = out.without_photo
        if out.file_ids:
            li.photo_file_ids = out.file_ids
        self.stats["sent"] += 1
        if out.without_photo:
            self.stats["without_photo"] += 1
        return True

    async def process_queue_once(self, limit: int = 50) -> int:
        async with self.sessionmaker() as session:
            now = utcnow()
            rows = (
                await session.execute(
                    select(Notification, User, Listing)
                    .join(User, User.id == Notification.user_id)
                    .join(Listing, Listing.id == Notification.listing_id)
                    .where(
                        Notification.status == NotificationStatus.PENDING,
                        (Notification.next_attempt_at.is_(None)) | (Notification.next_attempt_at <= now),
                    )
                    .order_by(Notification.created_at)
                    .limit(limit)
                    .with_for_update(of=Notification, skip_locked=True)
                )
            ).all()
            if not rows:
                return 0
            blocked: set[int] = set()
            for notif, user, li in rows:
                if user.id in blocked:
                    continue
                if user.status != UserStatus.ACTIVE or not user.notifications_enabled or li.status != ListingStatus.ACTIVE:
                    await session.delete(notif)
                    continue
                ok = await self.deliver(session, notif, user, li)
                if not ok and notif.status == NotificationStatus.PENDING and notif.attempts == 0:
                    blocked.add(user.id)
                await session.commit()
            return len(rows)

    async def run_forever(self, poll_sec: float = 2.0) -> None:
        while True:
            try:
                async with self.sessionmaker() as s:
                    self.limiter.global_rate = int(await st.get(s, "global_send_rate"))
                n = await self.process_queue_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("notification queue error")
                n = 0
            if n == 0:
                await asyncio.sleep(poll_sec)
