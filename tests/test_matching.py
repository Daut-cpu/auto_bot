from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.services.matching import ListingView, matches

NOW = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)


def lv(category="auto", price=Decimal(1000000), period=None, loc=1, date=NOW, auto=None, prop=None):
    return ListingView(category, price, period, loc, date, auto, prop)


def exp(ids):
    return set(ids)


def test_missing_field_rule():
    listing = lv(auto={"make": "Toyota", "mileage": None, "year": 2015})
    assert matches({}, "auto", listing, exp, NOW)
    assert not matches({"mileage_max": 100000}, "auto", listing, exp, NOW)  # пробег не указан
    assert matches({"year_min": 2010}, "auto", listing, exp, NOW)
    assert not matches({"year_min": 2016}, "auto", listing, exp, NOW)
    assert not matches({"locations": [1]}, "auto", lv(loc=None, auto={}), exp, NOW)
    assert not matches({"price_max": 10}, "auto", lv(price=None, auto={}), exp, NOW)


def test_category_and_choices():
    listing = lv(auto={"make": "Toyota", "model": "Camry", "body": "sedan", "vehicle_type": "car"})
    assert not matches({}, "property_sale", listing, exp, NOW)
    assert matches({"make": "toyota", "bodies": ["sedan", "suv"]}, "auto", listing, exp, NOW)
    assert not matches({"make": "BMW"}, "auto", listing, exp, NOW)
    assert not matches({"transmissions": ["manual"]}, "auto", listing, exp, NOW)


def test_rent_price_period_must_match():
    prop = {"property_type": "apartment", "rooms": 2, "rent_type": "daily"}
    listing = lv("property_rent", Decimal(3000), "day", prop=prop)
    assert matches({"price_max": 5000, "price_period": "day"}, "property_rent", listing, exp, NOW)
    assert not matches({"price_max": 5000, "price_period": "month"}, "property_rent", listing, exp, NOW)
    no_period = lv("property_rent", Decimal(3000), None, prop=prop)
    assert not matches({"price_max": 5000, "price_period": "day"}, "property_rent", no_period, exp, NOW)
    assert matches({"rent_types": ["daily", "winter"]}, "property_rent", listing, exp, NOW)
    assert not matches({"rent_types": ["winter"]}, "property_rent", listing, exp, NOW)


def test_rooms_and_land():
    apt = lv("property_sale", prop={"property_type": "apartment", "rooms": 5})
    assert matches({"rooms": ["4+"]}, "property_sale", apt, exp, NOW)
    assert not matches({"rooms": ["1", "2"]}, "property_sale", apt, exp, NOW)
    land = lv("property_sale", prop={"property_type": "land", "rooms": None})
    assert matches({"rooms": ["2"], "property_types": ["land", "apartment"]}, "property_sale", land, exp, NOW)
    unknown = lv("property_sale", prop={"property_type": "apartment", "rooms": None})
    assert not matches({"rooms": ["2"]}, "property_sale", unknown, exp, NOW)


def test_location_hierarchy():
    expand = lambda ids: set(ids) | ({11, 12} if 10 in ids else set())  # noqa: E731
    village = lv(loc=12, auto={})
    assert matches({"locations": [10]}, "auto", village, expand, NOW)
    assert not matches({"locations": [1]}, "auto", village, expand, NOW)


def test_freshness():
    old = lv(date=NOW - timedelta(days=5), auto={})
    assert matches({"freshness": "7d"}, "auto", old, exp, NOW)
    assert not matches({"freshness": "3d"}, "auto", old, exp, NOW)
    assert matches({"freshness": "any"}, "auto", old, exp, NOW)
    assert matches({"freshness": "today"}, "auto", lv(date=NOW - timedelta(minutes=5), auto={}), exp, NOW)
