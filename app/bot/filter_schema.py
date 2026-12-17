"""Описание полей фильтров по категориям и форматирование краткого описания."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.db.models import Category
from app.processing.locations import LocationResolver
from app.processing.normalize import PROPERTY_TYPES, RENT_TYPE_LABELS
from app.processing.prices import PERIOD_LABELS
from app.processing.vehicles import BODIES, DRIVES, ENGINES, TRANSMISSIONS, VEHICLE_TYPES
from app.services.matching import FRESHNESS, ROOM_CHOICES

CATEGORY_TITLES = {
    Category.AUTO: "🚗 Автомобили",
    Category.PROPERTY_SALE: "🏠 Покупка недвижимости",
    Category.PROPERTY_RENT: "🔑 Аренда недвижимости",
}


@dataclass(frozen=True)
class FieldDef:
    key: str  # ключ в params (для range — префикс key_min/key_max)
    label: str
    kind: str  # multi / single / range / location / make / model
    options: dict[str, str] = field(default_factory=dict)
    lo: float = 0
    hi: float = 0
    decimal: bool = False
    unit: str = ""
    extra: bool = False  # «дополнительные» параметры


LOC = FieldDef("locations", "📍 Локация", "location")
PRICE = FieldDef("price", "💰 Цена, ₽", "range", lo=0, hi=10_000_000_000, unit="₽")
FRESH = FieldDef("freshness", "🕒 Свежесть", "single", options=FRESHNESS)
ROOMS = FieldDef("rooms", "🚪 Комнаты", "multi", options={r: r for r in ROOM_CHOICES})
AREA = FieldDef("area", "📐 Площадь, м²", "range", lo=1, hi=100_000, unit="м²", extra=True)
FLOOR = FieldDef("floor", "🏢 Этаж", "range", lo=-2, hi=100, extra=True)

SCHEMA: dict[str, list[FieldDef]] = {
    Category.AUTO: [
        LOC,
        FieldDef("vehicle_types", "🚙 Тип транспорта", "multi", options=VEHICLE_TYPES),
        FieldDef("make", "🏷 Марка", "make"),
        FieldDef("model", "🔖 Модель", "model"),
        FieldDef("year", "📅 Год", "range", lo=1950, hi=2030),
        PRICE,
        FieldDef("mileage", "🛣 Пробег, км", "range", lo=0, hi=3_000_000, unit="км"),
        FieldDef("bodies", "🚘 Кузов", "multi", options=BODIES),
        FRESH,
        FieldDef("engines", "⛽ Двигатель", "multi", options=ENGINES, extra=True),
        FieldDef("transmissions", "⚙️ Коробка", "multi", options=TRANSMISSIONS, extra=True),
        FieldDef("drives", "🛞 Привод", "multi", options=DRIVES, extra=True),
        FieldDef("volume", "🔧 Объём двигателя, л", "range", lo=0.1, hi=12, decimal=True, unit="л", extra=True),
    ],
    Category.PROPERTY_SALE: [
        FieldDef("property_types", "🏘 Тип объекта", "multi", options=PROPERTY_TYPES),
        ROOMS,
        LOC,
        PRICE,
        FRESH,
        AREA,
        FLOOR,
    ],
    Category.PROPERTY_RENT: [
        FieldDef("rent_types", "🗓 Тип аренды", "multi", options=RENT_TYPE_LABELS),
        FieldDef("property_types", "🏘 Тип объекта", "multi", options=PROPERTY_TYPES),
        ROOMS,
        LOC,
        FieldDef("price_period", "⏱ Период цены", "single", options=PERIOD_LABELS),
        PRICE,
        FRESH,
        AREA,
        FLOOR,
    ],
}


def field_def(category: str, key: str) -> FieldDef | None:
    return next((f for f in SCHEMA.get(category, []) if f.key == key), None)


def _fmt_num(v, decimal: bool = False) -> str:
    if v is None:
        return ""
    if decimal:
        return f"{Decimal(str(v)).normalize():f}"
    return f"{int(v):,}".replace(",", " ")


def field_value_text(fd: FieldDef, params: dict, resolver: LocationResolver | None = None) -> str:
    if fd.kind == "range":
        lo, hi = params.get(f"{fd.key}_min"), params.get(f"{fd.key}_max")
        if lo is None and hi is None:
            return ""
        unit = f" {fd.unit}" if fd.unit and fd.key != "price" else ""
        if fd.key == "price":
            unit = " " + PERIOD_LABELS.get(params.get("price_period") or "", "₽")
        if lo is not None and hi is not None:
            return f"{_fmt_num(lo, fd.decimal)}–{_fmt_num(hi, fd.decimal)}{unit}"
        if lo is not None:
            return f"от {_fmt_num(lo, fd.decimal)}{unit}"
        return f"до {_fmt_num(hi, fd.decimal)}{unit}"
    val = params.get(fd.key)
    if not val:
        return ""
    if fd.kind == "multi":
        return ", ".join(fd.options.get(v, v) for v in val)
    if fd.kind == "single":
        return fd.options.get(val, val)
    if fd.kind == "location":
        if resolver is None:
            return f"{len(val)} шт."
        names = [resolver.entries[i].name for i in val if i in resolver.entries]
        return ", ".join(names) if names else ""
    return str(val)


def summary(category: str, params: dict, resolver: LocationResolver | None = None, short: bool = False) -> str:
    parts = []
    for fd in SCHEMA[category]:
        if fd.key == "price_period" and params.get("price_min") is None and params.get("price_max") is None:
            continue
        t = field_value_text(fd, params, resolver)
        if t:
            parts.append(t if short else f"{fd.label}: {t}")
    if short:
        return "; ".join(parts)[:60] or "все объявления"
    return "\n".join(parts) if parts else "Параметры не заданы — подойдут все объявления категории."


_RANGE_SPLIT = re.compile(r"^\s*(?P<lo>[\d\s.,]+)?\s*[-–—]\s*(?P<hi>[\d\s.,]+)?\s*$")


def _num(text: str, decimal: bool) -> float | int:
    t = text.replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not t or len(t) > 15:
        raise ValueError("Неверное число")
    try:
        d = Decimal(t)
    except InvalidOperation as e:
        raise ValueError("Введите число") from e
    if not decimal:
        if d != d.to_integral_value():
            raise ValueError("Введите целое число")
        return int(d)
    return float(d)


def parse_range(text: str, fd: FieldDef) -> tuple[float | int | None, float | int | None]:
    """«100-500», «от 100», «до 500», «100», «-» (сброс). Проверяет пределы и lo ≤ hi."""
    t = text.strip().lower()
    if t in ("-", "сброс", "любой", "любая", "любое", "0-0"):
        return None, None
    lo = hi = None
    m_from = re.fullmatch(r"от\s*([\d\s.,]+)(?:\s*до\s*([\d\s.,]+))?", t)
    m_to = re.fullmatch(r"до\s*([\d\s.,]+)", t)
    m_rng = _RANGE_SPLIT.fullmatch(t)
    if m_from:
        lo = _num(m_from.group(1), fd.decimal)
        if m_from.group(2):
            hi = _num(m_from.group(2), fd.decimal)
    elif m_to:
        hi = _num(m_to.group(1), fd.decimal)
    elif m_rng and (m_rng.group("lo") or m_rng.group("hi")):
        lo = _num(m_rng.group("lo"), fd.decimal) if m_rng.group("lo") else None
        hi = _num(m_rng.group("hi"), fd.decimal) if m_rng.group("hi") else None
    elif re.fullmatch(r"[\d\s.,]+", t):
        v = _num(t, fd.decimal)
        if fd.key == "year":
            lo = hi = v  # «2015» — ровно этот год
        else:
            hi = v  # одно число — верхняя граница
    else:
        raise ValueError("Не понял формат. Примеры: 100-500, от 100, до 500")
    for v in (lo, hi):
        if v is not None and not (fd.lo <= v <= fd.hi):
            raise ValueError(f"Значение должно быть в пределах {_fmt_num(fd.lo, fd.decimal)}–{_fmt_num(fd.hi, fd.decimal)}")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("Нижняя граница не может быть больше верхней")
    return lo, hi
