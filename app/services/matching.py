"""Filter Engine: сопоставление объявлений и фильтров (разделы 5–8).

Правило отсутствующих полей: если параметр задан в фильтре, а значения
в объявлении нет/не распознано — объявление фильтр не проходит.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Callable

from app.db.models import Category, Listing
from app.parsers.html_utils import MSK

FRESHNESS = {"today": "Сегодня", "3d": "3 дня", "7d": "7 дней", "any": "Любая"}
ROOM_CHOICES = ["1", "2", "3", "4+"]


@dataclass
class ListingView:
    category: str
    price_rub: Decimal | None
    price_period: str | None
    location_id: int | None
    effective_date: datetime
    auto: dict | None
    prop: dict | None

    @classmethod
    def from_listing(cls, li: Listing) -> "ListingView":
        auto = prop = None
        if li.auto is not None:
            a = li.auto
            auto = {k: getattr(a, k) for k in ("make", "model", "year", "mileage", "vehicle_type", "body", "engine", "transmission", "drive", "engine_volume")}
        if li.prop is not None:
            p = li.prop
            prop = {k: getattr(p, k) for k in ("property_type", "deal_type", "rent_type", "rooms", "area", "floor", "floors_total")}
        return cls(li.category, li.price_rub, li.price_period, li.location_id, li.effective_date, auto, prop)


def freshness_since(freshness: str | None, now: datetime | None = None) -> datetime | None:
    now = (now or datetime.now(MSK)).astimezone(MSK)
    if freshness == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if freshness == "3d":
        return now - timedelta(days=3)
    if freshness == "7d":
        return now - timedelta(days=7)
    return None


def _range_ok(value, lo, hi) -> bool:
    if lo is None and hi is None:
        return True
    if value is None:
        return False  # правило отсутствующих полей
    v = Decimal(str(value))
    if lo is not None and v < Decimal(str(lo)):
        return False
    if hi is not None and v > Decimal(str(hi)):
        return False
    return True


def _choice_ok(value, allowed: list | None) -> bool:
    if not allowed:
        return True
    return value is not None and value in allowed


def _rooms_ok(rooms: int | None, allowed: list[str] | None) -> bool:
    if not allowed:
        return True
    if rooms is None:
        return False
    for a in allowed:
        if a == "4+" and rooms >= 4:
            return True
        if a.isdigit() and rooms == int(a):
            return True
    return False


def matches(
    params: dict,
    category: str,
    lv: ListingView,
    expand_locations: Callable[[list[int]], set[int]],
    now: datetime | None = None,
) -> bool:
    if lv.category != category:
        return False

    since = freshness_since(params.get("freshness"), now)
    if since is not None and lv.effective_date < since:
        return False

    locs = params.get("locations") or []
    if locs:
        if lv.location_id is None or lv.location_id not in expand_locations(locs):
            return False

    pmin, pmax = params.get("price_min"), params.get("price_max")
    if pmin is not None or pmax is not None:
        if lv.price_rub is None:
            return False
        if category == Category.PROPERTY_RENT:
            # цены с разными периодами не сравниваются (раздел 7)
            if lv.price_period is None or lv.price_period != params.get("price_period"):
                return False
        if not _range_ok(lv.price_rub, pmin, pmax):
            return False

    if category == Category.AUTO:
        a = lv.auto or {}
        if not _choice_ok(a.get("vehicle_type"), params.get("vehicle_types")):
            return False
        if params.get("make") and (a.get("make") or "").lower() != params["make"].lower():
            return False
        if params.get("model") and (a.get("model") or "").lower() != params["model"].lower():
            return False
        if not _range_ok(a.get("year"), params.get("year_min"), params.get("year_max")):
            return False
        if not _range_ok(a.get("mileage"), params.get("mileage_min"), params.get("mileage_max")):
            return False
        if not _choice_ok(a.get("body"), params.get("bodies")):
            return False
        if not _choice_ok(a.get("engine"), params.get("engines")):
            return False
        if not _choice_ok(a.get("transmission"), params.get("transmissions")):
            return False
        if not _choice_ok(a.get("drive"), params.get("drives")):
            return False
        if not _range_ok(a.get("engine_volume"), params.get("volume_min"), params.get("volume_max")):
            return False
        return True

    p = lv.prop or {}
    if not _choice_ok(p.get("property_type"), params.get("property_types")):
        return False
    if category == Category.PROPERTY_RENT and not _choice_ok(p.get("rent_type"), params.get("rent_types")):
        return False
    if p.get("property_type") != "land" and not _rooms_ok(p.get("rooms"), params.get("rooms")):
        return False
    if not _range_ok(p.get("area"), params.get("area_min"), params.get("area_max")):
        return False
    if not _range_ok(p.get("floor"), params.get("floor_min"), params.get("floor_max")):
        return False
    return True
