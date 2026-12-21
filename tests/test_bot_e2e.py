"""Сквозные тесты бота через Dispatcher.feed_update с подменённой сессией Telegram API."""
from __future__ import annotations

import asyncio
import itertools
from datetime import datetime, timezone
from typing import Any

import pytest
import pytest_asyncio
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMediaGroup, SendPhoto, TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User as TgUser
from redis.asyncio import Redis
from sqlalchemy import select

from app.bot import delivery
from app.bot.callbacks import AD, FE, FL
from app.bot_main import build_dispatcher
from app.db.models import AdminAuditLog, Filter, Listing, Notification, Source, User
from app.services import settings as st
from app.services.notifier import Notifier
from tests.test_ingest import raw, run

ADMIN_ID = 999000999
_ids = itertools.count(1)


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.requests: list[TelegramMethod] = []
        self.fail_photo = False
        self.forbidden_chats: set[int] = set()

    async def close(self):
        pass

    async def stream_content(self, *a, **kw):  # pragma: no cover
        yield b""

    def _msg(self, chat_id: int, text: str | None = None, photo: bool = False) -> Message:
        return Message(
            message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type="private"), text=text,
            photo=[PhotoSize(file_id=f"fid{next(_ids)}", file_unique_id="u", width=1, height=1)] if photo else None,
        )

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> Any:
        self.requests.append(method)
        chat_id = getattr(method, "chat_id", None)
        if chat_id in self.forbidden_chats:
            raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
        if isinstance(method, (SendPhoto, SendMediaGroup)) and self.fail_photo:
            raise TelegramBadRequest(method=method, message="Bad Request: failed to get HTTP URL content")
        if isinstance(method, SendMediaGroup):
            return [self._msg(chat_id, photo=True) for _ in method.media]
        if isinstance(method, SendPhoto):
            return self._msg(chat_id, photo=True)
        ret = method.__returning__
        if ret is Message or "Message" in str(ret):
            return self._msg(chat_id or 0, getattr(method, "text", None))
        return True

    def texts(self) -> list[str]:
        return [getattr(m, "text", None) or getattr(m, "caption", None) or "" for m in self.requests]


_DP = None
_REDIS = None


@pytest_asyncio.fixture
async def env(sm):
    global _REDIS
    if _REDIS is None:
        _REDIS = Redis.from_url("redis://localhost:6379/15")
    redis = _REDIS
    try:
        await redis.flushdb()
    except Exception:  # pragma: no cover
        pytest.skip("Redis недоступен")
    fake = FakeSession()
    bot = Bot("123456:" + "A" * 35, session=fake, default=DefaultBotProperties(parse_mode="HTML"))
    notifier = Notifier(bot, sm)
    notifier.limiter.per_chat_interval = 0
    global _DP
    if _DP is None:  # роутеры модульные — диспетчер собираем один раз на сессию тестов
        _DP = build_dispatcher(sm, redis)
    dp = _DP
    dp["notifier"], dp["sessionmaker"], dp["redis"] = notifier, sm, redis
    yield {"bot": bot, "dp": dp, "fake": fake, "sm": sm, "redis": redis, "notifier": notifier}
    await redis.flushdb()


_upd = itertools.count(1)


async def send_text(env, uid: int, text: str):
    msg = Message(message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"),
                  from_user=TgUser(id=uid, is_bot=False, first_name="X", username="secret_name"), text=text)
    await env["dp"].feed_update(env["bot"], Update(update_id=next(_upd), message=msg))


async def press(env, uid: int, data: str):
    msg = Message(message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), text="x")
    cb = CallbackQuery(id=str(next(_ids)), from_user=TgUser(id=uid, is_bot=False, first_name="X"), chat_instance="c",
                       message=msg, data=data)
    await env["dp"].feed_update(env["bot"], Update(update_id=next(_upd), callback_query=cb))


async def wait_tasks():
    for _ in range(100):
        if not delivery._tasks:
            return
        await asyncio.sleep(0.05)


async def seed_listings(sm, n=12, photos=True):
    async with sm() as s:
        src = (await s.execute(select(Source).where(Source.code == "abkhazrealty"))).scalar_one()
        src.warmup_mode = False
        items = []
        for i in range(n):
            r = raw(str(100 + i))
            if photos:
                r.photos = [f"https://abkhazrealty.com/upload/{i}.jpg"]
            items.append(r)
        await run(s, src, items)


async def test_full_flow_create_filter_and_initial_delivery(env):
    sm, fake = env["sm"], env["fake"]
    await seed_listings(sm, 12)
    await send_text(env, 1001, "/start")
    await send_text(env, 1001, "/start")  # повторно — без дубликата
    async with sm() as s:
        users = (await s.execute(select(User))).scalars().all()
        assert [u.telegram_id for u in users] == [1001]
    await send_text(env, 1001, "🏠 Покупка недвижимости")
    assert any("новый фильтр" in t for t in fake.texts())
    await press(env, 1001, FE(a="open", f="price").pack())
    await send_text(env, 1001, "5000000-1000")  # нижняя > верхней
    assert any("Нижняя граница" in t for t in fake.texts())
    await send_text(env, 1001, "до 6000000")
    await press(env, 1001, FE(a="open", f="rooms").pack())
    await press(env, 1001, FE(a="tog", f="rooms", v="2").pack())
    await press(env, 1001, FE(a="save").pack())
    await wait_tasks()
    async with sm() as s:
        flt = (await s.execute(select(Filter))).scalar_one()
        assert flt.params["price_max"] == 6000000 and flt.params["rooms"] == ["2"]
        sent = (await s.execute(select(Notification).where(Notification.status == "sent"))).scalars().all()
        assert len(sent) == 10  # лимит первичной выдачи
    photos = [m for m in fake.requests if isinstance(m, SendPhoto)]
    assert len(photos) == 10 and photos[0].photo.startswith("https://abkhazrealty.com/")
    assert any("Показать ещё (2)" in str(m) for m in fake.requests)

    await press(env, 1001, FL(a="more", id=flt.id).pack())
    await wait_tasks()
    async with sm() as s:
        assert (await s.execute(select(Notification).where(Notification.status == "sent"))).scalars().all().__len__() == 12

    # Username/имя пользователя нигде не сохранены
    async with sm() as s:
        u = (await s.execute(select(User))).scalar_one()
        assert set(User.__table__.columns.keys()) == {"id", "telegram_id", "role", "status", "bot_blocked_at", "notifications_enabled", "created_at"}
        assert u.telegram_id == 1001


async def test_cannot_touch_foreign_filter(env):
    sm = env["sm"]
    await send_text(env, 1001, "/start")
    await send_text(env, 2002, "/start")
    async with sm() as s:
        owner = (await s.execute(select(User).where(User.telegram_id == 1001))).scalar_one()
        flt = Filter(user_id=owner.id, category="auto", params={})
        s.add(flt)
        await s.commit()
        fid = flt.id
    for action in ("off", "delok", "view", "edit", "more"):
        await press(env, 2002, FL(a=action, id=fid).pack())
    async with sm() as s:
        flt = await s.get(Filter, fid)
        assert flt is not None and flt.enabled
    assert any(getattr(m, "text", "") == "Фильтр не найден." for m in env["fake"].requests)


async def test_rate_limit(env):
    async with env["sm"]() as s:
        await st.set_value(s, "actions_per_minute", 5)
        await s.commit()
    st.invalidate()
    await send_text(env, 3003, "/start")
    for _ in range(7):
        await send_text(env, 3003, "ℹ️ Помощь")
    assert sum(1 for t in env["fake"].texts() if t == "Слишком часто, попробуйте через минуту.") == 1


async def test_text_input_length_limited(env):
    await send_text(env, 3004, "/start")
    await send_text(env, 3004, "x" * 500)
    assert "Слишком длинный ввод." in env["fake"].texts()


async def test_admin_panel_access_and_audit(env):
    sm = env["sm"]
    await send_text(env, 4004, "/start")
    await press(env, 4004, AD(a="stats").pack())  # не админ
    assert "Действие недоступно или устарело." in env["fake"].texts()
    async with sm() as s:
        assert (await s.execute(select(AdminAuditLog))).first() is None
        target = (await s.execute(select(User).where(User.telegram_id == 4004))).scalar_one()
    await send_text(env, ADMIN_ID, "/start")
    await press(env, ADMIN_ID, AD(a="stats").pack())
    assert any("Статистика" in t for t in env["fake"].texts())
    await press(env, ADMIN_ID, AD(a="ublock", v=str(target.id)).pack())
    await send_text(env, 4004, "ℹ️ Помощь")
    assert "Доступ к боту ограничен администратором." in env["fake"].texts()
    await press(env, ADMIN_ID, AD(a="set", v="max_filters_per_user").pack())
    await send_text(env, ADMIN_ID, "7")
    async with sm() as s:
        actions = [a for (a,) in (await s.execute(select(AdminAuditLog.action).order_by(AdminAuditLog.id))).all()]
        assert actions == ["user_block", "setting_change"]
        assert (await st.load_all(s, force=True))["max_filters_per_user"] == 7


async def test_photo_fallback_and_blocked_user(env):
    sm, fake, notifier = env["sm"], env["fake"], env["notifier"]
    await seed_listings(sm, 1)
    await send_text(env, 5005, "/start")
    await send_text(env, 5006, "/start")
    async with sm() as s:
        for tid in (5005, 5006):
            u = (await s.execute(select(User).where(User.telegram_id == tid))).scalar_one()
            s.add(Notification(user_id=u.id, listing_id=1, status="pending"))
        await s.commit()
    fake.fail_photo = True
    fake.forbidden_chats.add(5006)
    await notifier.process_queue_once()
    async with sm() as s:
        notes = {n.user_id: n for n in (await s.execute(select(Notification))).scalars().all()}
        users = {u.telegram_id: u for u in (await s.execute(select(User))).scalars().all()}
        n1 = notes[users[5005].id]
        assert n1.status == "sent" and n1.without_photo
        assert users[5006].status == "bot_blocked_by_user" and users[5006].id not in notes
    # /start снимает статус bot_blocked_by_user
    fake.forbidden_chats.clear()
    await send_text(env, 5006, "/start")
    async with sm() as s:
        u = (await s.execute(select(User).where(User.telegram_id == 5006))).scalar_one()
        assert u.status == "active"


async def test_delete_account_via_bot(env):
    sm = env["sm"]
    await send_text(env, 6006, "/start")
    await send_text(env, 6006, "🚗 Поиск автомобилей")
    await press(env, 6006, FE(a="save").pack())
    await wait_tasks()
    await press(env, 6006, "pr:delok")
    async with sm() as s:
        assert (await s.execute(select(User).where(User.telegram_id == 6006))).first() is None
        assert (await s.execute(select(Filter))).first() is None
    keys = [k async for k in env["redis"].scan_iter("fsm:*6006*")]
    assert keys == []


async def test_burst_limited_with_continue_button(env):
    """Много новых объявлений по фильтру сразу: приходят 10 самых свежих, остальные — по кнопке «Продолжить»."""
    from app.bot.callbacks import FL

    sm, fake, notifier = env["sm"], env["fake"], env["notifier"]
    await seed_listings(sm, 15, photos=False)
    await send_text(env, 7007, "/start")
    async with sm() as s:
        u = (await s.execute(select(User).where(User.telegram_id == 7007))).scalar_one()
        flt = Filter(user_id=u.id, category="property_sale", params={})
        s.add(flt)
        await s.flush()
        for li in (await s.execute(select(Listing))).scalars().all():
            s.add(Notification(user_id=u.id, listing_id=li.id, filter_id=flt.id, status="pending"))
        await s.commit()
        fid = flt.id
    fake.requests.clear()
    while await notifier.process_queue_once():
        pass
    texts = fake.texts()
    cards = [t for t in texts if "Гагр" in t]
    assert len(cards) == 10
    assert texts[-1].startswith("По фильтру") and "5" in texts[-1]
    markup = fake.requests[-1].reply_markup
    assert markup.inline_keyboard[0][0].text == "Продолжить (5)"
    # кнопка — то же, что «Показать ещё»: оставшиеся 5 объявлений
    fake.requests.clear()
    await press(env, 7007, FL(a="more", id=fid).pack())
    await wait_tasks()
    assert len([t for t in fake.texts() if "Гагр" in t]) == 5
    async with sm() as s:
        sent = (await s.execute(select(Notification).where(Notification.status == "sent"))).scalars().all()
        assert len(sent) == 15
