from __future__ import annotations

from aiogram import Router
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import main_menu

router = Router(name="fallback")


@router.message()
async def unknown_message(message: Message, is_admin: bool = False) -> None:
    await message.answer("Не понял. Воспользуйтесь меню ниже.", reply_markup=main_menu(is_admin))


@router.callback_query()
async def unknown_callback(cb: CallbackQuery) -> None:
    await cb.answer("Действие недоступно или устарело.", show_alert=True)
