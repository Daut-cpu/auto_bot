"""Разбор цен, валют, периодов аренды и числовых характеристик."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

PERIOD_DAY = "day"
PERIOD_MONTH = "month"
PERIOD_SEASON = "season"
PERIODS = (PERIOD_DAY, PERIOD_MONTH, PERIOD_SEASON)
PERIOD_LABELS = {PERIOD_DAY: "₽/сутки", PERIOD_MONTH: "₽/месяц", PERIOD_SEASON: "₽/сезон"}

RENT_DAILY = "daily"
RENT_LONG = "long"
RENT_WINTER = "winter"
RENT_TYPES = (RENT_DAILY, RENT_LONG, RENT_WINTER)
RENT_DEFAULT_PERIOD = {RENT_DAILY: PERIOD_DAY, RENT_LONG: PERIOD_MONTH, RENT_WINTER: PERIOD_SEASON}

_CURRENCY_PATTERNS = [
    ("USD", re.compile(r"\$|usd|долл|у\.\s?е\.", re.I)),
    ("EUR", re.compile(r"€|eur|евро", re.I)),
    ("RUB", re.compile(r"₽|руб|rub|\bр\.?(?:\s|$)", re.I)),
]

_NUMBER = re.compile(r"\d[\d\s\u00a0\u202f.,']*")

_MULTIPLIERS = [
    (re.compile(r"^\s*(?:млн|mln|миллион)", re.I), Decimal(1_000_000)),
    (re.compile(r"^\s*(?:тыс|т\.\s?р|тысяч)", re.I), Decimal(1_000)),
]


def detect_currency(text: str) -> str | None:
    for code, pat in _CURRENCY_PATTERNS:
        if pat.search(text):
            return code
    return None


def _to_decimal(num: str) -> Decimal | None:
    s = num.strip().replace("\u00a0", " ").replace("\u202f", " ").replace("'", " ")
    s = s.rstrip(".,")
    # "1 500 000" / "1.500.000" / "1,5"
    if re.fullmatch(r"\d{1,3}([ .]\d{3})+", s):
        s = re.sub(r"[ .]", "", s)
    elif re.fullmatch(r"\d{1,3}(,\d{3})+", s):
        s = s.replace(",", "")
    else:
        s = s.replace(" ", "").replace(",", ".")
        if s.count(".") > 1:
            s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_price(text: str | None) -> tuple[Decimal | None, str | None]:
    """Возвращает (сумма, валюта). Валюта None — если не удалось определить."""
    if not text:
        return None, None
    m = _NUMBER.search(text)
    if not m:
        return None, None
    amount = _to_decimal(m.group(0))
    if amount is None or amount <= 0:
        return None, None
    tail = text[m.end():]
    for pat, mult in _MULTIPLIERS:
        if pat.search(tail[:12]):
            amount *= mult
            break
    return amount, detect_currency(text)


def parse_period(text: str | None) -> str | None:
    if not text:
        return None
    t = text.lower()
    if re.search(r"сут|/\s*д(ен|н)|в\s+день|за\s+день|ночь|посуточ", t):
        return PERIOD_DAY
    if re.search(r"мес|/\s*м\b|в\s+м\b|длительн|помесяч", t):
        return PERIOD_MONTH
    if re.search(r"сезон|зимовк|за\s+зиму", t):
        return PERIOD_SEASON
    return None


def parse_rent_type(text: str | None) -> str | None:
    if not text:
        return None
    t = text.lower()
    if "зимовк" in t or "на зиму" in t:
        return RENT_WINTER
    if "посуточ" in t or "сутк" in t:
        return RENT_DAILY
    if "длительн" in t or "долгосроч" in t or "помесяч" in t:
        return RENT_LONG
    return None


def parse_int(text: str | None, lo: int | None = None, hi: int | None = None) -> int | None:
    if text is None:
        return None
    if isinstance(text, int):
        val = text
    else:
        m = _NUMBER.search(str(text))
        if not m:
            return None
        d = _to_decimal(m.group(0))
        if d is None:
            return None
        val = int(d)
    if lo is not None and val < lo:
        return None
    if hi is not None and val > hi:
        return None
    return val


def parse_decimal(text: str | None, lo: float | None = None, hi: float | None = None) -> Decimal | None:
    if text is None:
        return None
    m = re.search(r"\d+(?:[.,]\d+)?", str(text))
    if not m:
        return None
    try:
        d = Decimal(m.group(0).replace(",", "."))
    except InvalidOperation:
        return None
    if lo is not None and d < Decimal(str(lo)):
        return None
    if hi is not None and d > Decimal(str(hi)):
        return None
    return d


def parse_rooms(text: str | None) -> int | None:
    if not text:
        return None
    t = text.lower()
    if "студи" in t:
        return 1
    m = re.search(r"(\d+)\s*-?\s*(?:х|к|комн|ком\.|-комнат)", t)
    if m:
        return parse_int(m.group(1), 1, 50)
    words = {"одно": 1, "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4, "пяти": 5}
    for w, n in words.items():
        if re.search(rf"{w}\s*комнат", t):
            return n
    return None


def format_rub(amount: Decimal | int | float | None) -> str:
    if amount is None:
        return ""
    n = int(Decimal(amount).quantize(Decimal(1)))
    return f"{n:,}".replace(",", " ") + " ₽"
