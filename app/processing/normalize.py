"""Нормализация «сырого» объявления в единую структуру (разделы 10, 17 — Data Processing).

Отсутствующие значения остаются None — ничего не выдумывается (раздел 23, п. 2).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from app.db.models import Category
from app.parsers.base import RawListing
from app.parsers.html_utils import clean
from app.processing import vehicles as V
from app.processing.contacts import mask_contacts
from app.processing.locations import LocationResolver
from app.processing.prices import (
    PERIOD_DAY,
    PERIOD_MONTH,
    RENT_DAILY,
    RENT_LONG,
    parse_decimal,
    parse_int,
    parse_period,
    parse_price,
    parse_rent_type,
    parse_rooms,
)
from app.processing.urls import normalize_url, url_hash

PROPERTY_TYPES = {"apartment": "Квартира", "house": "Дом", "land": "Земельный участок"}
RENT_TYPE_LABELS = {"daily": "Посуточно", "long": "Длительно", "winter": "Зимовка"}

MIN_REAL_PRICE = Decimal(100)

_LOC_LABELS = ("город", "район", "населенный пункт", "населённый пункт", "местоположение", "расположение", "локация", "регион")
_ADDR_LABELS = ("адрес", "улица")


@dataclass
class NormalizedListing:
    source_id: int
    external_id: str | None
    url: str
    url_hash: str
    fingerprint: str
    content_hash: str
    category: str
    title: str
    description: str
    price_original: Decimal | None
    currency: str | None
    price_period: str | None
    location_id: int | None
    location_raw: str | None
    address: str | None
    published_at: datetime | None
    photo_urls: list[str]
    auto: dict | None = None
    prop: dict | None = None
    sold: bool = False
    details_loaded: bool = False
    deferred: bool = False
    unrecognized_location: str | None = None
    list_signature: str | None = None
    extra: dict = field(default_factory=dict)


def _attr(attrs: dict[str, str], *needles: str, exclude: tuple[str, ...] = ()) -> str | None:
    for k, v in attrs.items():
        kl = k.lower()
        if any(n in kl for n in needles) and not any(x in kl for x in exclude):
            return v
    return None


def detect_property_type(*texts: str | None) -> str | None:
    for t in texts:
        if not t:
            continue
        tl = t.lower()
        if re.search(r"квартир|студи|апартамент|комнат[аы]\b", tl):
            return "apartment"
        if re.search(r"\bдом\b|\bдома\b|коттедж|дача|таунхаус|особняк|вилл|домовладен", tl):
            return "house"
        if re.search(r"участ|земл|\bсот(ок|ки|ка)\b", tl):
            return "land"
    return None


def detect_deal(*texts: str | None) -> str | None:
    for t in texts:
        if not t:
            continue
        tl = t.lower()
        if re.search(r"аренд|сда[её]тся|сдам|сниму|посуточ|зимовк|длительн", tl):
            return "rent"
        if re.search(r"прода|продаж|купить", tl):
            return "sale"
    return None


def _sha(*parts: object) -> str:
    return hashlib.sha256("|".join("" if p is None else str(p) for p in parts).encode()).hexdigest()


def normalize(
    raw: RawListing,
    source_id: int,
    resolver: LocationResolver,
    known_makes: list[str] | None = None,
) -> NormalizedListing:
    attrs = {clean(k): clean(v) for k, v in raw.attrs.items() if k and v}
    title = clean(raw.title)[:300]
    description = mask_contacts(raw.description or "")[:5000]
    url = normalize_url(raw.url)

    price_text = raw.price_text or _attr(attrs, "цена", "стоимость")
    amount, currency = parse_price(price_text)
    if amount is not None and amount < MIN_REAL_PRICE:
        amount, currency = None, None  # «1 ₽» и т. п. — заглушка «цена по запросу», не цена
    if amount is not None and currency is None:
        # Валюта не указана явно: на рублёвых источниках цифры без знака — рубли, только если в
        # конфигурации источника задана валюта по умолчанию (hints.default_currency).
        currency = raw.hints.get("default_currency")
        if currency is None:
            amount = None

    category = raw.category
    auto = prop = None
    price_period = None

    if category == Category.AUTO:
        auto = _auto_details(title, attrs, raw.hints, known_makes)
    else:
        deal = raw.hints.get("deal") or detect_deal(
            title, _attr(attrs, "сделк", "тип объявления"), _attr(attrs, "аренд"), price_text
        )
        rent_type = raw.hints.get("rent_type") or parse_rent_type(
            " ".join(filter(None, [_attr(attrs, "тип аренды", "срок аренды", "аренда"), title, price_text]))
        )
        if deal is None and (rent_type or parse_period(price_text)):
            deal = "rent"
        if deal is None:
            deal = detect_deal(description[:500])
        if deal is None:
            deal = "sale"
        category = Category.PROPERTY_RENT if deal == "rent" else Category.PROPERTY_SALE
        prop = _property_details(title, attrs, raw.hints, description)
        prop["deal_type"] = deal
        if deal == "rent":
            prop["rent_type"] = rent_type or parse_rent_type(description[:500])
            price_period = parse_period(price_text)
            if price_period is None and prop["rent_type"] == RENT_DAILY:
                price_period = PERIOD_DAY
            elif price_period is None and prop["rent_type"] == RENT_LONG:
                price_period = PERIOD_MONTH
        else:
            prop["rent_type"] = None

    loc_text = raw.location_text or _attr(attrs, *_LOC_LABELS)
    address = raw.address or _attr(attrs, *_ADDR_LABELS)
    location_id = resolver.resolve(loc_text, address, title)
    location_raw = clean(loc_text or address or "")[:256] or None
    unrecognized = None if location_id else (location_raw or "(не указана)")

    fingerprint = _sha(
        source_id, category, title.lower(), amount, currency, (location_raw or "").lower(),
        (auto or {}).get("year"), (auto or {}).get("mileage"), (prop or {}).get("rooms"), (prop or {}).get("area"),
    )
    content_hash = _sha(title, description, amount, currency, price_period, location_raw, sorted(attrs.items()), raw.photos, raw.sold)

    return NormalizedListing(
        source_id=source_id,
        external_id=raw.external_id,
        url=url,
        url_hash=url_hash(url),
        fingerprint=fingerprint,
        content_hash=content_hash,
        category=category,
        title=title,
        description=description,
        price_original=amount,
        currency=currency,
        price_period=price_period,
        location_id=location_id,
        location_raw=location_raw,
        address=clean(address)[:300] if address else None,
        published_at=raw.published_at,
        photo_urls=list(raw.photos),
        auto=auto,
        prop=prop,
        sold=raw.sold,
        details_loaded=raw.details_loaded,
        deferred=raw.hints.get("details_deferred") == "1",
        unrecognized_location=unrecognized,
        list_signature=raw.list_signature,
    )


def _area_m2(text: str | None, default_unit: str = "") -> Decimal | None:
    """Площадь в м²: «90 кв.м.» → 90, «15 сот.» → 1500, «1 га» → 10000. Заглушки (≤ 1 м²) — не значение."""
    if not text:
        return None
    d = parse_decimal(text, 0.01, 10_000_000)
    if d is None:
        return None
    t = text.lower()
    if "га" in re.sub(r"[^а-я]", " ", t).split() or re.search(r"\bгектар", t):
        d *= 10000
    elif "сот" in t or (default_unit == "сот" and not re.search(r"м2|м²|кв", t)):
        d *= 100
    if d <= 1:
        return None
    return d.quantize(Decimal("0.01")).normalize()


def _auto_details(title: str, attrs: dict[str, str], hints: dict, known_makes: list[str] | None) -> dict:
    make_raw = _attr(attrs, "марка")
    model_raw = _attr(attrs, "модель")
    make = V.norm_make(make_raw, known_makes) if make_raw else None
    model = clean(model_raw)[:64] if model_raw else None
    if not make:
        make, t_model = V.split_make_model(title, known_makes)
        model = model or t_model
    year = parse_int(_attr(attrs, "год"), 1950, datetime.now().year + 1)
    if year is None:
        m = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", title)
        year = int(m.group(1)) if m else None
    mileage_text = _attr(attrs, "пробег")
    mileage = None
    if mileage_text:
        mileage = parse_int(mileage_text, 0, 3_000_000)
        if mileage is not None and re.search(r"тыс", mileage_text.lower()) and mileage < 3000:
            mileage *= 1000
    body = V.norm_body(_attr(attrs, "кузов")) or V.norm_body(title)
    vtype = V.norm_vehicle_type(" ".join(filter(None, [_attr(attrs, "тип транспорта", "тип тс", "вид транспорта"), hints.get("vehicle_type"), title])), body)
    engine_text = _attr(attrs, "двигатель", "топливо", "тип двигателя")
    volume_text = _attr(attrs, "объем", "объём")
    volume = None
    for t in (volume_text, engine_text):
        if t:
            d = parse_decimal(t)
            if d is not None and d > 100:  # см³ → литры
                d = (d / 1000).quantize(Decimal("0.1"))
            if d is not None and Decimal("0.1") <= d <= Decimal("12"):
                volume = d
                break
    return {
        "make": make,
        "model": model,
        "year": year,
        "mileage": mileage,
        "vehicle_type": vtype,
        "body": body,
        "engine": V.norm_engine(engine_text),
        "transmission": V.norm_transmission(_attr(attrs, "коробк", "кпп", "трансмисс")),
        "drive": V.norm_drive(_attr(attrs, "привод")),
        "engine_volume": volume,
    }


def _property_details(title: str, attrs: dict[str, str], hints: dict, description: str) -> dict:
    ptype = hints.get("property_type") or detect_property_type(
        _attr(attrs, "тип объекта", "тип недвижимости", "вид объекта", "категория"), title
    )
    rooms = None
    rooms_text = _attr(attrs, "комнат", exclude=("площадь",))
    if rooms_text:
        rooms = parse_int(rooms_text, 1, 50) or parse_rooms(rooms_text)
    if rooms is None:
        rooms = parse_rooms(title)
    area = _area_m2(_attr(attrs, "общая площадь", "площадь", exclude=("участ", "кухн", "жил")))
    if area is None and ptype == "land":
        area = _area_m2(_attr(attrs, "площадь участка", "участок"), default_unit="сот")
    floor = floors_total = None
    floor_text = _attr(attrs, "этаж", exclude=("этажност", "этажей", "всего"))
    if floor_text:
        m = re.match(r"\s*(-?\d+)\s*(?:/|из)\s*(\d+)", floor_text)
        if m:
            floor, floors_total = int(m.group(1)), int(m.group(2))
        else:
            floor = parse_int(floor_text, -2, 100)
    if floors_total is None:
        floors_total = parse_int(_attr(attrs, "этажност", "этажей", "всего этаж"), 1, 100)
    return {
        "property_type": ptype,
        "rooms": None if ptype == "land" else rooms,
        "area": area,
        "floor": floor,
        "floors_total": floors_total,
        "condition": (_attr(attrs, "ремонт", "состояние") or None),
        "building_type": (_attr(attrs, "тип дома", "тип здания", "материал стен", "материал") or None),
    }
