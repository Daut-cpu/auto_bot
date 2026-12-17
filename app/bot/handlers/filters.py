"""Создание, редактирование и управление фильтрами (разделы 5–8)."""
from __future__ import annotations

from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import texts
from app.bot.callbacks import FE, FL
from app.bot.delivery import can_run_initial_search, deliver_batch, spawn
from app.bot.filter_schema import CATEGORY_TITLES, SCHEMA, field_def, field_value_text, parse_range, summary
from app.bot.keyboards import kb
from app.db.models import Category, Filter, User
from app.processing.locations import DISTRICT
from app.processing.prices import RENT_DEFAULT_PERIOD
from app.services import reference
from app.services import settings as st
from app.services.notifier import Notifier

router = Router(name="filters")
PAGE = 24


class FilterEdit(StatesGroup):
    editing = State()
    input_range = State()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def own_filter(session: AsyncSession, user: User, filter_id: int) -> Filter | None:
    """Проверка владельца: ID из callback_data недоверенный (раздел 8.2)."""
    return (
        await session.execute(select(Filter).where(Filter.id == filter_id, Filter.user_id == user.id))
    ).scalar_one_or_none()


def clean_params(params: dict) -> dict:
    return {k: v for k, v in params.items() if v not in (None, [], "", {})}


# ---------------------------------------------------------------- редактор
async def render_editor(session: AsyncSession, data: dict) -> tuple[str, object]:
    cat, params = data["cat"], data["params"]
    resolver = await reference.get_resolver(session)
    mode = "редактирование фильтра" if data.get("fid") else "новый фильтр"
    text = (
        f"<b>{CATEGORY_TITLES[cat]}</b> — {mode}\n\n{summary(cat, params, resolver)}\n\n"
        "Выберите параметр (все необязательны) и нажмите «Сохранить»."
    )
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for fd in SCHEMA[cat]:
        if fd.kind == "model" and not params.get("make"):
            continue
        val = field_value_text(fd, params, resolver)
        label = f"{fd.label}: {val}" if val else fd.label
        if len(label) > 32:
            label = label[:31] + "…"
        row.append((label, FE(a="open", f=fd.key).pack()))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("✅ Сохранить", FE(a="save").pack()), ("❌ Отмена", FE(a="cancel").pack())])
    return text, kb(rows)


async def show_editor(target: Message | CallbackQuery, session: AsyncSession, state: FSMContext, new_message: bool = False) -> None:
    data = await state.get_data()
    await state.set_state(FilterEdit.editing)
    text, markup = await render_editor(session, data)
    if isinstance(target, CallbackQuery) and not new_message:
        try:
            await target.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            pass
        await target.answer()
    else:
        msg = target.message if isinstance(target, CallbackQuery) else target
        await msg.answer(text, reply_markup=markup)


async def start_new(message: Message, session: AsyncSession, state: FSMContext, user: User, cat: str) -> None:
    limit = int(await st.get(session, "max_filters_per_user"))
    count = (await session.execute(select(func.count(Filter.id)).where(Filter.user_id == user.id))).scalar_one()
    if count >= limit:
        await message.answer(f"Достигнут технический лимит фильтров ({limit}). Удалите или измените существующий фильтр в «⚙️ Мои фильтры».")
        return
    params: dict = {"freshness": "any"}
    if cat == Category.PROPERTY_RENT:
        params["price_period"] = "month"
    await state.clear()
    await state.update_data(cat=cat, params=params, fid=None, period_explicit=False)
    await show_editor(message, session, state)


@router.message(F.text == texts.BTN_AUTO)
async def new_auto(message: Message, session: AsyncSession, state: FSMContext, user: User) -> None:
    await start_new(message, session, state, user, Category.AUTO)


@router.message(F.text == texts.BTN_SALE)
async def new_sale(message: Message, session: AsyncSession, state: FSMContext, user: User) -> None:
    await start_new(message, session, state, user, Category.PROPERTY_SALE)


@router.message(F.text == texts.BTN_RENT)
async def new_rent(message: Message, session: AsyncSession, state: FSMContext, user: User) -> None:
    await start_new(message, session, state, user, Category.PROPERTY_RENT)


async def _require_draft(cb: CallbackQuery, state: FSMContext) -> dict | None:
    data = await state.get_data()
    if "cat" not in data or await state.get_state() not in (FilterEdit.editing.state, FilterEdit.input_range.state):
        await cb.answer("Редактор устарел. Начните заново из меню.", show_alert=True)
        return None
    return data


def _option_rows(options: list[tuple[str, str]], per_row: int = 2) -> list[list[tuple[str, str]]]:
    return [options[i:i + per_row] for i in range(0, len(options), per_row)]


async def _open_field(cb: CallbackQuery, session: AsyncSession, state: FSMContext, data: dict, key: str, page: int = 0, loc_parent: int | None = None) -> None:
    cat, params = data["cat"], data["params"]
    fd = field_def(cat, key)
    if fd is None:
        await cb.answer()
        return
    footer = [("Сбросить", FE(a="clr", f=key).pack()), ("⬅️ Готово", FE(a="back").pack())]
    if fd.kind in ("multi", "single"):
        current = params.get(key)
        opts = []
        for code, label in fd.options.items():
            on = (code in (current or [])) if fd.kind == "multi" else (current == code)
            opts.append((("✅ " if on else "") + label, FE(a="tog" if fd.kind == "multi" else "set", f=key, v=code).pack()))
        rows = _option_rows(opts) + [footer]
        await cb.message.edit_text(f"{fd.label}: выберите {'один или несколько вариантов' if fd.kind == 'multi' else 'вариант'}.", reply_markup=kb(rows))
    elif fd.kind == "range":
        await state.set_state(FilterEdit.input_range)
        await state.update_data(awaiting=key)
        hint = {
            "price": "Например: 500000-1500000, «от 500000» или «до 1500000».",
            "year": "Например: 2010-2020, «от 2015» или «2018».",
            "mileage": "Например: «до 150000» или 50000-120000.",
            "volume": "Например: 1.6-2.5 или «до 2».",
            "area": "Например: 30-80, «от 30» или «до 80». Для участков — тоже в м² (1 сотка = 100 м²).",
        }.get(key, "Например: 30-80, «от 30» или «до 80».")
        if key == "price" and cat == Category.PROPERTY_RENT:
            hint += "\nПериод цены выбирается отдельно (₽/сутки, ₽/месяц, ₽/сезон)."
        await cb.message.edit_text(f"{fd.label}\n\nОтправьте диапазон сообщением. {hint}\n«-» — сбросить.", reply_markup=kb([footer]))
    elif fd.kind == "location":
        resolver = await reference.get_resolver(session)
        selected = set(params.get("locations") or [])
        entries = resolver.children(loc_parent)
        rows = []
        for e in entries:
            row = [(("✅ " if e.id in selected else "") + e.name, FE(a="tog", f="locations", v=str(e.id)).pack())]
            if e.kind == DISTRICT and resolver.children(e.id):
                row.append(("▸ сёла", FE(a="loc", v=str(e.id)).pack()))
            rows.append(row)
        if loc_parent is not None:
            rows.append([("⬅️ К списку", FE(a="loc", v="").pack())])
        rows.append(footer)
        await state.update_data(loc_parent=loc_parent)
        title = "📍 Локация: выберите один или несколько вариантов. Выбор района включает его сёла."
        if loc_parent is not None and loc_parent in resolver.entries:
            title = f"📍 {resolver.entries[loc_parent].name}: сёла"
        await cb.message.edit_text(title, reply_markup=kb(rows))
    elif fd.kind in ("make", "model"):
        if fd.kind == "make":
            values = await reference.known_makes(session)
        else:
            values = await reference.models_for(session, params.get("make") or "")
        await state.update_data(**{f"{fd.kind}_values": values})
        if not values:
            await cb.answer("Справочник моделей для этой марки пока пуст — пополняется из объявлений.", show_alert=True)
            return
        chunk = values[page * PAGE:(page + 1) * PAGE]
        opts = [(v[:30], FE(a="set", f=key, v=str(page * PAGE + i)).pack()) for i, v in enumerate(chunk)]
        rows = _option_rows(opts, 3)
        nav = []
        if page > 0:
            nav.append(("◀️", FE(a="page", f=key, v=str(page - 1)).pack()))
        if (page + 1) * PAGE < len(values):
            nav.append(("▶️", FE(a="page", f=key, v=str(page + 1)).pack()))
        if nav:
            rows.append(nav)
        rows.append([("Любая (сбросить)", FE(a="clr", f=key).pack()), ("⬅️ Назад", FE(a="back").pack())])
        await cb.message.edit_text(f"{fd.label}: выберите из списка.", reply_markup=kb(rows))
    await cb.answer()


@router.callback_query(FE.filter())
async def editor_cb(cb: CallbackQuery, callback_data: FE, session: AsyncSession, state: FSMContext, user: User,
                    bot: Bot, notifier: Notifier, sessionmaker: async_sessionmaker, redis: Redis) -> None:
    data = await _require_draft(cb, state)
    if data is None:
        return
    a, key, v = callback_data.a, callback_data.f, callback_data.v
    cat, params = data["cat"], dict(data["params"])

    if a == "cancel":
        await state.clear()
        await cb.message.edit_text("Изменения отменены.")
        await cb.answer()
        return
    if a == "back":
        await state.update_data(awaiting=None)
        await show_editor(cb, session, state)
        return
    if a == "save":
        await save_filter(cb, session, state, user, bot, notifier, sessionmaker, redis)
        return
    if a == "open":
        await _open_field(cb, session, state, data, key)
        return
    if a == "page":
        await _open_field(cb, session, state, data, key, page=max(0, int(v or 0)))
        return
    if a == "loc":
        await _open_field(cb, session, state, data, "locations", loc_parent=int(v) if v.isdigit() else None)
        return

    fd = field_def(cat, key)
    if fd is None:
        await cb.answer()
        return

    if a == "clr":
        if fd.kind == "range":
            params.pop(f"{key}_min", None)
            params.pop(f"{key}_max", None)
        else:
            params.pop(key, None)
        if key == "make":
            params.pop("model", None)
        await state.update_data(params=params, awaiting=None)
        await show_editor(cb, session, state)
        return

    if a == "tog":
        if fd.kind == "location":
            resolver = await reference.get_resolver(session)
            if not v.isdigit() or int(v) not in resolver.entries:
                await cb.answer()
                return
            cur = list(params.get("locations") or [])
            iv = int(v)
            cur.remove(iv) if iv in cur else cur.append(iv)
            params["locations"] = cur
            await state.update_data(params=params)
            await _open_field(cb, session, state, {**data, "params": params}, "locations", loc_parent=data.get("loc_parent"))
            return
        if v not in fd.options:
            await cb.answer()
            return
        cur = list(params.get(key) or [])
        cur.remove(v) if v in cur else cur.append(v)
        params[key] = cur
        if key == "rent_types" and not data.get("period_explicit"):
            # Период цены по умолчанию подставляется по типу аренды (раздел 7)
            if len(cur) == 1:
                params["price_period"] = RENT_DEFAULT_PERIOD[cur[0]]
        await state.update_data(params=params)
        await _open_field(cb, session, state, {**data, "params": params}, key)
        return

    if a == "set":
        if fd.kind in ("make", "model"):
            values = data.get(f"{fd.kind}_values") or []
            if not v.isdigit() or int(v) >= len(values):
                await cb.answer()
                return
            params[key] = values[int(v)]
            if key == "make":
                params.pop("model", None)
        else:
            if v not in fd.options:
                await cb.answer()
                return
            params[key] = v
            if key == "price_period":
                await state.update_data(period_explicit=True)
        await state.update_data(params=params)
        await show_editor(cb, session, state)
        return

    await cb.answer()


@router.message(FilterEdit.input_range, F.text)
async def range_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    data = await state.get_data()
    key = data.get("awaiting")
    fd = field_def(data.get("cat", ""), key or "")
    if fd is None or fd.kind != "range":
        await state.set_state(FilterEdit.editing)
        return
    try:
        lo, hi = parse_range(message.text, fd)
    except ValueError as e:
        await message.answer(f"⚠️ {e}. Попробуйте ещё раз или «-» для сброса.")
        return
    params = dict(data["params"])
    params[f"{key}_min"], params[f"{key}_max"] = lo, hi
    await state.update_data(params=params, awaiting=None)
    await show_editor(message, session, state, new_message=True)


async def save_filter(cb: CallbackQuery, session: AsyncSession, state: FSMContext, user: User,
                      bot: Bot, notifier: Notifier, sessionmaker: async_sessionmaker, redis: Redis) -> None:
    data = await state.get_data()
    cat, params = data["cat"], clean_params(dict(data["params"]))
    if cat == Category.PROPERTY_RENT and ("price_min" in params or "price_max" in params) and not params.get("price_period"):
        await cb.answer("Выберите период цены (₽/сутки, ₽/месяц или ₽/сезон).", show_alert=True)
        return
    if cat not in Category.ALL:
        await cb.answer()
        return
    fid = data.get("fid")
    if fid:
        flt = await own_filter(session, user, int(fid))
        if flt is None:
            await state.clear()
            await cb.answer("Фильтр не найден.", show_alert=True)
            return
        flt.params = params
        flt.enabled = True
        flt.updated_at = utcnow()
    else:
        limit = int(await st.get(session, "max_filters_per_user"))
        count = (await session.execute(select(func.count(Filter.id)).where(Filter.user_id == user.id))).scalar_one()
        if count >= limit:
            await cb.answer(f"Достигнут лимит фильтров ({limit}).", show_alert=True)
            return
        flt = Filter(user_id=user.id, category=cat, params=params, enabled=True)
        session.add(flt)
    await session.flush()
    ok, left = await can_run_initial_search(session, flt)
    await session.commit()
    await state.clear()
    resolver = await reference.get_resolver(session)
    await cb.message.edit_text(f"✅ Фильтр сохранён.\n\n<b>{CATEGORY_TITLES[cat]}</b>\n{summary(cat, params, resolver)}")
    await cb.answer()
    if ok:
        await cb.message.answer("🔎 Ищу подходящие объявления в базе…")
        spawn(deliver_batch(bot, notifier, sessionmaker, redis, user.id, cb.from_user.id, flt.id, first=True))
    else:
        await cb.message.answer(f"Поиск по базе для этого фильтра можно запускать не чаще раза в минуту (через {left} с). Новые объявления придут автоматически.")


# ---------------------------------------------------------------- мои фильтры
async def render_list(session: AsyncSession, user: User) -> tuple[str, object]:
    filters = (await session.execute(select(Filter).where(Filter.user_id == user.id).order_by(Filter.id))).scalars().all()
    if not filters:
        return "У вас пока нет фильтров. Создайте фильтр через меню: 🚗, 🏠 или 🔑.", None
    resolver = await reference.get_resolver(session)
    icons = {Category.AUTO: "🚗", Category.PROPERTY_SALE: "🏠", Category.PROPERTY_RENT: "🔑"}
    rows = []
    for f in filters:
        label = f"{'🟢' if f.enabled else '⚪️'} {icons.get(f.category, '')} {summary(f.category, f.params or {}, resolver, short=True)}"
        rows.append([(label[:60], FL(a="view", id=f.id).pack())])
    return f"<b>⚙️ Мои фильтры</b> ({len(filters)})\n🟢 — включён, ⚪️ — отключён.", kb(rows)


@router.message(F.text == texts.BTN_FILTERS)
async def my_filters(message: Message, session: AsyncSession, user: User, state: FSMContext) -> None:
    await state.clear()
    text, markup = await render_list(session, user)
    await message.answer(text, reply_markup=markup)


async def render_filter(session: AsyncSession, flt: Filter) -> tuple[str, object]:
    resolver = await reference.get_resolver(session)
    text = (
        f"<b>{CATEGORY_TITLES[flt.category]}</b> — {'включён 🟢' if flt.enabled else 'отключён ⚪️'}\n\n"
        f"{summary(flt.category, flt.params or {}, resolver)}"
    )
    markup = kb([
        [("⏸ Отключить" if flt.enabled else "▶️ Включить", FL(a="off" if flt.enabled else "on", id=flt.id).pack()),
         ("✏️ Изменить", FL(a="edit", id=flt.id).pack())],
        [("🗑 Удалить", FL(a="del", id=flt.id).pack()), ("⬅️ К списку", FL(a="list").pack())],
    ])
    return text, markup


@router.callback_query(FL.filter())
async def filter_actions(cb: CallbackQuery, callback_data: FL, session: AsyncSession, user: User, state: FSMContext,
                         bot: Bot, notifier: Notifier, sessionmaker: async_sessionmaker, redis: Redis) -> None:
    a = callback_data.a
    if a == "list":
        text, markup = await render_list(session, user)
        await cb.message.edit_text(text, reply_markup=markup)
        await cb.answer()
        return
    flt = await own_filter(session, user, callback_data.id)
    if flt is None:
        # Чужой или удалённый фильтр — никаких действий (защита от подмены callback_data)
        await cb.answer("Фильтр не найден.", show_alert=True)
        return
    if a == "view":
        text, markup = await render_filter(session, flt)
        await cb.message.edit_text(text, reply_markup=markup)
    elif a in ("on", "off"):
        flt.enabled = a == "on"
        flt.updated_at = utcnow()
        ok = False
        if flt.enabled:
            ok, _ = await can_run_initial_search(session, flt)
        await session.commit()
        text, markup = await render_filter(session, flt)
        await cb.message.edit_text(text, reply_markup=markup)
        if ok:
            spawn(deliver_batch(bot, notifier, sessionmaker, redis, user.id, cb.from_user.id, flt.id, first=True))
    elif a == "edit":
        await state.clear()
        await state.update_data(cat=flt.category, params=dict(flt.params or {}), fid=flt.id, period_explicit=True)
        await show_editor(cb, session, state)
        return
    elif a == "del":
        await cb.message.edit_text(
            "Удалить фильтр?",
            reply_markup=kb([[("✅ Удалить", FL(a="delok", id=flt.id).pack()), ("Отмена", FL(a="view", id=flt.id).pack())]]),
        )
    elif a == "delok":
        await session.delete(flt)
        await session.commit()
        text, markup = await render_list(session, user)
        await cb.message.edit_text("Фильтр удалён.\n\n" + text, reply_markup=markup)
    elif a == "more":
        if not flt.enabled:
            await cb.answer("Фильтр отключён.", show_alert=True)
            return
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        spawn(deliver_batch(bot, notifier, sessionmaker, redis, user.id, cb.from_user.id, flt.id, first=False))
    await cb.answer()
