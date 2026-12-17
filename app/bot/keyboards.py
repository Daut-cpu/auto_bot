from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from app.bot import texts


def main_menu(is_admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=texts.BTN_AUTO)],
        [KeyboardButton(text=texts.BTN_SALE), KeyboardButton(text=texts.BTN_RENT)],
        [KeyboardButton(text=texts.BTN_FILTERS), KeyboardButton(text=texts.BTN_PROFILE)],
        [KeyboardButton(text=texts.BTN_HELP), KeyboardButton(text=texts.BTN_PRIVACY)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=texts.BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """rows: [[(text, callback_data), ...], ...]"""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=c) for t, c in row] for row in rows]
    )
