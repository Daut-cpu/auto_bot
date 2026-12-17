"""Профиль: роль, статус, дата регистрации, подписка, уведомления, удаление аккаунта (раздел 4, 15.4)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import texts
from app.bot.callbacks import PR
from app.bot.keyboards import kb
from app.db.models import User
from app.parsers.html_utils import MSK
from app.services import accounts

router = Router(name="profile")

STATUS_LABELS = {"active": "активен", "blocked_by_admin": "заблокирован", "bot_blocked_by_user": "бот заблокирован"}


async def profile_view(session: AsyncSession, user: User, is_admin: bool) -> tuple[str, object]:
    sub = await accounts.active_subscription(session, user.id)
    if sub is None:
        sub_text = "нет"
    elif sub.ends_at is None:
        sub_text = "активна (бессрочно)"
    else:
        sub_text = f"активна до {sub.ends_at.astimezone(MSK):%d.%m.%Y}"
    role = "ADMIN" if is_admin else user.role
    text = (
        "<b>👤 Мой профиль</b>\n\n"
        f"Роль: {role}\n"
        f"Статус: {STATUS_LABELS.get(user.status, user.status)}\n"
        f"Дата регистрации: {user.created_at.astimezone(MSK):%d.%m.%Y}\n"
        f"Подписка: {sub_text}\n"
        f"Уведомления: {'включены' if user.notifications_enabled else 'выключены'}"
    )
    markup = kb([
        [("🔕 Выключить уведомления" if user.notifications_enabled else "🔔 Включить уведомления", PR(a="notif").pack())],
        [("🗑 Удалить аккаунт", PR(a="del").pack())],
    ])
    return text, markup


@router.message(F.text == texts.BTN_PROFILE)
async def show_profile(message: Message, session: AsyncSession, user: User, is_admin: bool) -> None:
    text, markup = await profile_view(session, user, is_admin)
    await message.answer(text, reply_markup=markup)


@router.callback_query(PR.filter(F.a == "notif"))
async def toggle_notifications(cb: CallbackQuery, session: AsyncSession, user: User, is_admin: bool) -> None:
    user.notifications_enabled = not user.notifications_enabled
    await session.flush()
    text, markup = await profile_view(session, user, is_admin)
    await cb.message.edit_text(text, reply_markup=markup)
    await cb.answer("Сохранено")


@router.callback_query(PR.filter(F.a == "del"))
async def ask_delete(cb: CallbackQuery) -> None:
    await cb.message.edit_text(
        "Удалить аккаунт? Будут удалены ваш Telegram ID, все фильтры, настройки и история отправок. "
        "Отменить удаление будет нельзя.",
        reply_markup=kb([[("✅ Да, удалить", PR(a="delok").pack()), ("Отмена", PR(a="cancel").pack())]]),
    )
    await cb.answer()


@router.callback_query(PR.filter(F.a == "cancel"))
async def cancel_delete(cb: CallbackQuery, session: AsyncSession, user: User, is_admin: bool) -> None:
    text, markup = await profile_view(session, user, is_admin)
    await cb.message.edit_text(text, reply_markup=markup)
    await cb.answer()


@router.callback_query(PR.filter(F.a == "delok"))
async def confirm_delete(cb: CallbackQuery, session: AsyncSession, user: User, state: FSMContext, redis: Redis) -> None:
    await state.clear()
    await accounts.delete_account(session, user, redis)
    await session.commit()
    await cb.message.edit_text("Аккаунт и все связанные данные удалены.")
    await cb.message.answer("Чтобы снова пользоваться ботом, нажмите /start.", reply_markup=ReplyKeyboardRemove())
    await cb.answer()
