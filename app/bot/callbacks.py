"""Фабрики callback_data. Данные кнопок недоверенные: ID проверяются на владельца (раздел 8.2)."""
from aiogram.filters.callback_data import CallbackData


class FE(CallbackData, prefix="fe"):
    """Редактор фильтра (черновик хранится на сервере в FSM)."""

    a: str  # open / tog / set / clr / back / save / cancel / loc / page / input
    f: str = ""
    v: str = ""


class FL(CallbackData, prefix="fl"):
    """Действия с сохранёнными фильтрами."""

    a: str  # list / view / on / off / edit / del / delok / more
    id: int = 0


class PR(CallbackData, prefix="pr"):
    a: str  # notif / del / delok / cancel


class AD(CallbackData, prefix="ad"):
    a: str
    v: str = ""
