from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import texts
from app.bot.keyboards import main_menu
from app.services import accounts

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession, state: FSMContext, is_admin: bool) -> None:
    await state.clear()
    user, _created = await accounts.register(session, message.from_user.id)
    if user.status == "blocked_by_admin" and not is_admin:
        await message.answer(texts.BLOCKED)
        return
    await message.answer(texts.WELCOME, reply_markup=main_menu(is_admin))


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext, is_admin: bool) -> None:
    await state.clear()
    await message.answer("Главное меню", reply_markup=main_menu(is_admin))


@router.message(Command("help"))
@router.message(F.text == texts.BTN_HELP)
async def cmd_help(message: Message) -> None:
    await message.answer(texts.HELP)


@router.message(Command("privacy"))
@router.message(F.text == texts.BTN_PRIVACY)
async def cmd_privacy(message: Message) -> None:
    await message.answer(texts.PRIVACY)
