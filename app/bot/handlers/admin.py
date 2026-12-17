"""Админ-панель внутри бота (раздел 16). Доступ только для ADMIN_TELEGRAM_ID; все действия — в журнал."""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, TelegramObject
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import texts
from app.bot.callbacks import AD
from app.bot.keyboards import kb
from app.db.models import ExchangeRate, Filter, Location, Source, UnrecognizedLocation, User, UserStatus
from app.parsers.html_utils import MSK
from app.processing.locations import CITY, DISTRICT, VILLAGE
from app.services import accounts, cleanup, currency, reference, stats
from app.services import settings as st
from app.services.audit import log_admin_action

router = Router(name="admin")


class IsAdmin(BaseFilter):
    async def __call__(self, event: TelegramObject) -> bool:
        u = getattr(event, "from_user", None)
        return u is not None and accounts.is_admin(u.id)


router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class AdminInput(StatesGroup):
    waiting = State()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def texts_escape(s: str) -> str:
    return html.escape(s or "")


def _dt(d: datetime | None) -> str:
    return d.astimezone(MSK).strftime("%d.%m.%Y %H:%M") if d else "—"


MENU = kb([
    [("👥 Пользователи", AD(a="users").pack()), ("📊 Статистика", AD(a="stats").pack())],
    [("🌐 Источники", AD(a="sources").pack()), ("⚙️ Настройки", AD(a="settings").pack())],
    [("📍 Локации", AD(a="locs").pack()), ("💱 Курсы валют", AD(a="rates").pack())],
    [("🧹 Очистка сейчас", AD(a="cleanup").pack())],
])
BACK = [("⬅️ Админ-меню", AD(a="menu").pack())]


async def _edit(cb: CallbackQuery, text: str, markup=None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        await cb.message.answer(text, reply_markup=markup)
    await cb.answer()


@router.message(F.text == texts.BTN_ADMIN)
async def admin_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("<b>🛠 Админ-панель</b>", reply_markup=MENU)


# ------------------------------------------------------------------ пользователи
async def user_card(session: AsyncSession, u: User) -> tuple[str, object]:
    sub = await accounts.active_subscription(session, u.id)
    nfilters = (await session.execute(select(func.count(Filter.id)).where(Filter.user_id == u.id))).scalar_one()
    sub_text = "нет" if sub is None else ("бессрочно" if sub.ends_at is None else f"до {_dt(sub.ends_at)}")
    text = (
        f"<b>Пользователь #{u.id}</b>\nРоль: {u.role}\nСтатус: {u.status}\n"
        f"Регистрация: {_dt(u.created_at)}\nПодписка: {sub_text}\nФильтров: {nfilters}"
    )
    block = ("🔓 Разблокировать", AD(a="uunblock", v=str(u.id)).pack()) if u.status == UserStatus.BLOCKED_BY_ADMIN \
        else ("⛔ Заблокировать", AD(a="ublock", v=str(u.id)).pack())
    rows = [[block]]
    rows.append([(f"PREMIUM {m} мес", AD(a="prem", v=f"{u.id}-{m}").pack()) for m in accounts.SUBSCRIPTION_PLANS])
    rows.append([("PREMIUM бессрочно", AD(a="prem", v=f"{u.id}-0").pack()), ("Снять PREMIUM", AD(a="unprem", v=str(u.id)).pack())])
    rows.append(BACK)
    return text, kb(rows)


async def _user_by_id(session: AsyncSession, v: str) -> User | None:
    uid = v.split("-")[0]
    return await session.get(User, int(uid)) if uid.isdigit() else None


# ------------------------------------------------------------------ источники
async def source_card(s: Source) -> tuple[str, object]:
    text = (
        f"<b>{s.name}</b> ({s.code})\n"
        f"Включён: {'да' if s.enabled else 'нет'}\n"
        f"Первичная загрузка (без уведомлений): {'вкл' if s.warmup_mode else 'выкл'}\n"
        f"Интервал: {s.interval_minutes} мин\n"
        f"Последний запуск: {_dt(s.last_run_at)}\n"
        f"Последняя успешная проверка: {_dt(s.last_success_at)}\n"
        f"Найдено объявлений (последний проход): {s.last_found}\n"
        f"Статус: {'выполняется' if s.running_since else 'ожидание'}; ошибок подряд: {s.consecutive_failures}\n"
        f"Последняя ошибка: {(s.last_error or '—')[:300]} ({_dt(s.last_error_at)})"
    )
    rows = [
        [("⏸ Выключить" if s.enabled else "▶️ Включить", AD(a="srctoggle", v=str(s.id)).pack()),
         ("Прогрев: выкл" if s.warmup_mode else "Прогрев: вкл", AD(a="srcwarm", v=str(s.id)).pack())],
        [("⏱ Интервал", AD(a="srcint", v=str(s.id)).pack()), ("🚀 Запустить сейчас", AD(a="srcrun", v=str(s.id)).pack())],
        [("⬅️ Источники", AD(a="sources").pack())],
    ]
    return text, kb(rows)


@router.callback_query(AD.filter())
async def admin_cb(cb: CallbackQuery, callback_data: AD, session: AsyncSession, state: FSMContext, redis: Redis) -> None:
    a, v = callback_data.a, callback_data.v
    if a == "menu":
        await state.clear()
        await _edit(cb, "<b>🛠 Админ-панель</b>", MENU)

    # --- пользователи
    elif a == "users":
        await state.set_state(AdminInput.waiting)
        await state.update_data(admin_action="user_lookup")
        await _edit(cb, "Отправьте Telegram ID пользователя для поиска.", kb([BACK]))
    elif a in ("u", "ublock", "uunblock", "prem", "unprem"):
        u = await _user_by_id(session, v)
        if u is None:
            await cb.answer("Пользователь не найден", show_alert=True)
            return
        if a == "ublock":
            if accounts.is_admin(u.telegram_id):
                await cb.answer("Нельзя заблокировать администратора", show_alert=True)
                return
            u.status = UserStatus.BLOCKED_BY_ADMIN
            await log_admin_action(session, "user_block", u.telegram_id)
        elif a == "uunblock":
            u.status = UserStatus.ACTIVE
            await log_admin_action(session, "user_unblock", u.telegram_id)
        elif a == "prem":
            tail = v.split("-")[1] if "-" in v else "0"
            months = int(tail) if tail.isdigit() else 0
            if months and months not in accounts.SUBSCRIPTION_PLANS:
                await cb.answer()
                return
            await accounts.grant_premium(session, u, months or None)
            await log_admin_action(session, "premium_grant", u.telegram_id, details=f"months={months or 'unlimited'}")
        elif a == "unprem":
            await accounts.revoke_premium(session, u)
            await log_admin_action(session, "premium_revoke", u.telegram_id)
        await session.commit()
        text, markup = await user_card(session, u)
        await _edit(cb, text, markup)

    # --- статистика
    elif a == "stats":
        await _edit(cb, await stats.collect(session), kb([BACK]))

    # --- источники
    elif a == "sources":
        rows = (await session.execute(select(Source).order_by(Source.id))).scalars().all()
        buttons = [[(f"{'🟢' if s.enabled else '⚪️'} {s.name}", AD(a="src", v=str(s.id)).pack())] for s in rows]
        await _edit(cb, "<b>🌐 Источники</b>", kb(buttons + [BACK]))
    elif a in ("src", "srctoggle", "srcwarm", "srcrun", "srcint"):
        s = await session.get(Source, int(v)) if v.isdigit() else None
        if s is None:
            await cb.answer("Источник не найден", show_alert=True)
            return
        if a == "srctoggle":
            s.enabled = not s.enabled
            if s.enabled:
                # повторное включение после длительного простоя — режим прогрева (раздел 9)
                if s.disabled_at and utcnow() - s.disabled_at > timedelta(hours=24):
                    s.warmup_mode = True
                s.disabled_at = None
            else:
                s.disabled_at = utcnow()
            await log_admin_action(session, "source_toggle", details=f"{s.code} enabled={s.enabled}")
        elif a == "srcwarm":
            s.warmup_mode = not s.warmup_mode
            await log_admin_action(session, "source_warmup", details=f"{s.code} warmup={s.warmup_mode}")
        elif a == "srcrun":
            s.run_requested_at = utcnow()
            await log_admin_action(session, "source_run", details=s.code)
            await cb.answer("Запуск запрошен — выполнится в течение ~15 секунд")
        elif a == "srcint":
            await state.set_state(AdminInput.waiting)
            await state.update_data(admin_action=f"interval:{s.id}")
            await _edit(cb, f"Интервал парсинга для {s.name}, минут (1–1440). Текущий: {s.interval_minutes}.", kb([BACK]))
            return
        await session.commit()
        text, markup = await source_card(s)
        await _edit(cb, text, markup)

    # --- настройки
    elif a == "settings":
        cfg = await st.load_all(session, force=True)
        lines = ["<b>⚙️ Настройки</b>"]
        buttons = []
        for i, d in enumerate(st.SETTINGS):
            lines.append(f"{i + 1}. {d.title}: <code>{cfg[d.key]}</code>")
            buttons.append((str(i + 1), AD(a="set", v=d.key).pack()))
        rows = [buttons[i:i + 6] for i in range(0, len(buttons), 6)] + [BACK]
        await _edit(cb, "\n".join(lines) + "\n\nВыберите номер для изменения.", kb(rows))
    elif a == "set":
        if v not in st.SETTINGS_BY_KEY:
            await cb.answer()
            return
        d = st.SETTINGS_BY_KEY[v]
        await state.set_state(AdminInput.waiting)
        await state.update_data(admin_action=f"setting:{v}")
        rng = f" (от {int(d.lo)} до {int(d.hi)})" if d.lo is not None else ""
        await _edit(cb, f"{d.title}{rng}. Отправьте новое значение.", kb([BACK]))

    # --- локации
    elif a == "locs":
        unrec = (await session.execute(select(UnrecognizedLocation).order_by(UnrecognizedLocation.count.desc()).limit(20))).scalars().all()
        lines = ["<b>📍 Справочник локаций</b>", "", "Нераспознанные локации (топ-20):"]
        lines += [f"• {texts_escape(u.raw)} — {u.count}" for u in unrec] or ["• нет"]
        rows = [
            [("📋 Список", AD(a="loclist").pack()), ("➕ Добавить", AD(a="locadd").pack())],
            [("✏️ Синонимы", AD(a="locsyn").pack()), ("🚫 Отключить", AD(a="locoff").pack())],
            BACK,
        ]
        await _edit(cb, "\n".join(lines), kb(rows))
    elif a == "loclist":
        locs = (await session.execute(select(Location).order_by(Location.sort_order, Location.name))).scalars().all()
        by_parent: dict[int | None, list[Location]] = {}
        for loc in locs:
            by_parent.setdefault(loc.parent_id, []).append(loc)
        lines = ["<b>Справочник</b>"]
        for loc in by_parent.get(None, []):
            mark = "" if loc.is_active else " (откл.)"
            lines.append(f"• {texts_escape(loc.name)}{mark} [{', '.join(map(texts_escape, loc.synonyms or []))}]")
            for ch in by_parent.get(loc.id, []):
                lines.append(f"   ◦ {texts_escape(ch.name)}{'' if ch.is_active else ' (откл.)'} [{', '.join(map(texts_escape, ch.synonyms or []))}]")
        await _edit(cb, "\n".join(lines)[:4000], kb([[("⬅️ Локации", AD(a="locs").pack())]]))
    elif a in ("locadd", "locsyn", "locoff"):
        prompts = {
            "locadd": "Отправьте: <code>Название; тип (город/район/село); родитель (для села — название района); синонимы через запятую</code>\n"
                      "Пример: <code>Бабышира; село; Гулрыпшский район; Бабушара, Бабушере</code>",
            "locsyn": "Отправьте: <code>Название = синоним1, синоним2</code>\nДля совпадения по началу слова добавьте *, например <code>гагрск*</code>.",
            "locoff": "Отправьте название локации, которую нужно отключить (или включить обратно).",
        }
        await state.set_state(AdminInput.waiting)
        await state.update_data(admin_action=a)
        await _edit(cb, prompts[a], kb([[("⬅️ Локации", AD(a="locs").pack())]]))

    # --- курсы
    elif a in ("rates", "ratesupd"):
        if a == "ratesupd":
            try:
                await currency.fetch_rates(session)
                n = await currency.recalc_foreign_prices(session)
                await log_admin_action(session, "currency_refresh", details=f"recalculated={n}")
                await session.commit()
            except Exception as e:
                await log_admin_action(session, "currency_refresh", result="error", details=type(e).__name__)
                await session.commit()
                await cb.answer(f"Ошибка получения курса: {type(e).__name__}", show_alert=True)
        lines = ["<b>💱 Курсы валют</b>", f"Источник: {texts_escape(str(await st.get(session, 'currency_source_url')))}"]
        for code in currency.SUPPORTED:
            r = (await session.execute(select(ExchangeRate).where(ExchangeRate.currency == code).order_by(ExchangeRate.fetched_at.desc()).limit(1))).scalar_one_or_none()
            lines.append(f"{code}: {r.rate_to_rub:.4f} ₽ (получен {_dt(r.fetched_at)})" if r else f"{code}: нет данных")
        await _edit(cb, "\n".join(lines), kb([[("🔄 Обновить сейчас", AD(a="ratesupd").pack())], BACK]))

    # --- очистка
    elif a == "cleanup":
        res = await cleanup.run_cleanup(session, redis)
        await log_admin_action(session, "cleanup_manual", details=str(res)[:500])
        await session.commit()
        await _edit(cb, "Очистка выполнена:\n" + "\n".join(f"• {k}: {v}" for k, v in res.items()), kb([BACK]))
    else:
        await cb.answer()


KIND_MAP = {"город": CITY, "city": CITY, "район": DISTRICT, "district": DISTRICT, "село": VILLAGE, "village": VILLAGE}


@router.message(AdminInput.waiting, F.text)
async def admin_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    data = await state.get_data()
    action: str = data.get("admin_action") or ""
    text = message.text.strip()

    if action == "user_lookup":
        if not text.isdigit() or len(text) > 15:
            await message.answer("Нужен числовой Telegram ID.")
            return
        u = await accounts.get_user(session, int(text))
        await log_admin_action(session, "user_lookup", int(text), result="ok" if u else "not_found")
        await session.commit()
        await state.clear()
        if u is None:
            await message.answer("Пользователь не найден.", reply_markup=kb([BACK]))
            return
        card, markup = await user_card(session, u)
        await message.answer(card, reply_markup=markup)
        return

    if action.startswith("setting:"):
        key = action.split(":", 1)[1]
        try:
            value = st.validate(key, text)
        except ValueError as e:
            await message.answer(f"⚠️ {e}")
            return
        old = (await st.load_all(session, force=True))[key]
        await st.set_value(session, key, value)
        await log_admin_action(session, "setting_change", details=f"{key}: {old} -> {value}")
        await session.commit()
        await state.clear()
        await message.answer(f"Сохранено: {texts_escape(st.SETTINGS_BY_KEY[key].title)} = {texts_escape(str(value))}", reply_markup=kb([[("⚙️ Настройки", AD(a='settings').pack())], BACK]))
        return

    if action.startswith("interval:"):
        sid = int(action.split(":", 1)[1])
        if not text.isdigit() or not (1 <= int(text) <= 1440):
            await message.answer("Нужно целое число от 1 до 1440.")
            return
        s = await session.get(Source, sid)
        if s is None:
            await state.clear()
            return
        old = s.interval_minutes
        s.interval_minutes = int(text)
        await log_admin_action(session, "source_interval", details=f"{s.code}: {old} -> {text}")
        await session.commit()
        await state.clear()
        card, markup = await source_card(s)
        await message.answer(card, reply_markup=markup)
        return

    if action == "locadd":
        parts = [p.strip() for p in text.split(";")]
        if len(parts) < 2 or not parts[0] or parts[1].lower() not in KIND_MAP:
            await message.answer("Формат: Название; тип (город/район/село); родитель; синонимы")
            return
        name, kind = parts[0][:128], KIND_MAP[parts[1].lower()]
        parent_id = None
        if len(parts) > 2 and parts[2]:
            parent = (await session.execute(select(Location).where(func.lower(Location.name) == parts[2].lower()))).scalar_one_or_none()
            if parent is None:
                await message.answer("Родительская локация не найдена.")
                return
            parent_id = parent.id
        syn = [x.strip()[:64] for x in (parts[3] if len(parts) > 3 else "").split(",") if x.strip()]
        session.add(Location(name=name, kind=kind, parent_id=parent_id, synonyms=syn))
        await log_admin_action(session, "location_add", details=f"{name} ({kind})")
        await session.commit()
        reference.invalidate_locations()
        await state.clear()
        await message.answer(f"Локация «{texts_escape(name)}» добавлена.", reply_markup=kb([[("⬅️ Локации", AD(a='locs').pack())]]))
        return

    if action == "locsyn":
        if "=" not in text:
            await message.answer("Формат: Название = синоним1, синоним2")
            return
        name, syns = text.split("=", 1)
        loc = (await session.execute(select(Location).where(func.lower(Location.name) == name.strip().lower()))).scalar_one_or_none()
        if loc is None:
            await message.answer("Локация не найдена.")
            return
        new = [x.strip()[:64] for x in syns.split(",") if x.strip()]
        loc.synonyms = list(dict.fromkeys([*(loc.synonyms or []), *new]))
        await session.execute(UnrecognizedLocation.__table__.delete().where(func.lower(UnrecognizedLocation.raw).in_([n.lower() for n in new])))
        await log_admin_action(session, "location_synonyms", details=f"{loc.name}: +{len(new)}")
        await session.commit()
        reference.invalidate_locations()
        await state.clear()
        await message.answer(f"Синонимы для «{texts_escape(loc.name)}» обновлены.", reply_markup=kb([[("⬅️ Локации", AD(a='locs').pack())]]))
        return

    if action == "locoff":
        loc = (await session.execute(select(Location).where(func.lower(Location.name) == text.lower()))).scalar_one_or_none()
        if loc is None:
            await message.answer("Локация не найдена.")
            return
        loc.is_active = not loc.is_active
        await log_admin_action(session, "location_toggle", details=f"{loc.name} active={loc.is_active}")
        await session.commit()
        reference.invalidate_locations()
        await state.clear()
        await message.answer(f"«{texts_escape(loc.name)}»: {'включена' if loc.is_active else 'отключена'}.", reply_markup=kb([[("⬅️ Локации", AD(a='locs').pack())]]))
        return

    await state.clear()

