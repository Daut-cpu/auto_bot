"""Маскирование контактов продавцов в текстах объявлений (раздел 10)."""
from __future__ import annotations

import re

_PHONE_CANDIDATE = re.compile(r"(?<![\w+])\+?\d[\d\s\-().]{5,22}\d(?!\w)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MESSENGER_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog|wa\.me|api\.whatsapp\.com|chat\.whatsapp\.com|"
    r"vk\.com|instagram\.com|ok\.ru)/[^\s,;)]*"
    r"|viber://[^\s,;)]*|whatsapp://[^\s,;)]*|tg://[^\s,;)]*",
    re.IGNORECASE,
)
_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{4,31}\b")

PHONE_MASK_SUFFIX = "***-**-**"


def _is_phone(raw: str) -> bool:
    digits = re.sub(r"\D", "", raw)
    n = len(digits)
    if raw.lstrip().startswith("+") and 10 <= n <= 15:
        return True
    if n == 11 and digits[0] in "78":
        return True
    if n == 10 and digits[0] == "9":
        return True
    # Местные номера вида 123-45-67 / 2-23-45 с дефисами
    if 5 <= n <= 7 and "-" in raw and not re.fullmatch(r"\d{1,3}(?: \d{3})+", raw.strip()):
        return True
    return False


def _mask_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits[0] in "78":
        return f"+7 {digits[1:4]} {PHONE_MASK_SUFFIX}"
    if len(digits) == 10 and digits[0] == "9":
        return f"+7 {digits[0:3]} {PHONE_MASK_SUFFIX}"
    return "[телефон скрыт]"


def mask_contacts(text: str | None) -> str:
    if not text:
        return ""
    text = _EMAIL.sub("[email скрыт]", text)
    text = _MESSENGER_LINK.sub("[контакт скрыт]", text)
    text = _HANDLE.sub("[контакт скрыт]", text)

    def repl(m: re.Match[str]) -> str:
        raw = m.group(0)
        return _mask_phone(raw) if _is_phone(raw) else raw

    return _PHONE_CANDIDATE.sub(repl, text)
