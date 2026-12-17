from decimal import Decimal

import pytest

from app.bot.filter_schema import SCHEMA, field_def, parse_range
from app.parsers.abkhaz_auto import AbkhazAutoParser
from app.parsers.abkhazrealty import AbkhazRealtyParser
from app.parsers.base import RawListing
from app.parsers.html_utils import parse_ru_date
from app.privacy import redact, uid_hash
from app.processing.contacts import mask_contacts
from app.processing.normalize import normalize
from app.processing.prices import parse_period, parse_price, parse_rent_type, parse_rooms
from app.processing.urls import domain_allowed, is_safe_photo_url, normalize_url
from app.processing.vehicles import norm_make, split_make_model


@pytest.mark.parametrize("text,expected_fragment", [
    ("Звоните +7 940 123-45-67", "+7 940 ***-**-**"),
    ("тел. 89401234567 Ахра", "+7 940 ***-**-**"),
    ("8 (940) 765 43 21", "+7 940 ***-**-**"),
    ("пишите на ivan@mail.ru", "[email скрыт]"),
    ("WhatsApp: wa.me/79401234567", "[контакт скрыт]"),
    ("t.me/seller_abkh", "[контакт скрыт]"),
    ("ТГ @seller_abkh", "[контакт скрыт]"),
])
def test_mask_contacts(text, expected_fragment):
    out = mask_contacts(text)
    assert expected_fragment in out
    assert "1234567" not in out and "765 43 21" not in out and "ivan@" not in out


def test_mask_contacts_keeps_prices_and_years():
    text = "Цена 1 500 000 руб, 2015 год, пробег 120 000 км, площадь 45 м²"
    assert mask_contacts(text) == text


@pytest.mark.parametrize("text,amount,cur", [
    ("1 500 000 ₽", Decimal(1500000), "RUB"),
    ("Цена: 2.300.000 руб.", Decimal(2300000), "RUB"),
    ("$15 000", Decimal(15000), "USD"),
    ("45 000 €", Decimal(45000), "EUR"),
    ("3,5 млн руб", Decimal("3500000"), "RUB"),
    ("150 тыс. р.", Decimal(150000), "RUB"),
    ("договорная", None, None),
])
def test_parse_price(text, amount, cur):
    a, c = parse_price(text)
    assert a == amount
    assert c == cur


def test_periods_and_rent_types():
    assert parse_period("3000 ₽/сутки") == "day"
    assert parse_period("25 000 руб в месяц") == "month"
    assert parse_period("80000 за сезон") == "season"
    assert parse_period("1 000 000 ₽") is None
    assert parse_rent_type("Зимовка") == "winter"
    assert parse_rent_type("Посуточно") == "daily"
    assert parse_rent_type("Длительно") == "long"
    assert parse_rooms("2-комнатная квартира") == 2
    assert parse_rooms("Студия у моря") == 1
    assert parse_rooms("3к кв") == 3


def test_abkhazrealty_ids():
    p = AbkhazRealtyParser.__new__(AbkhazRealtyParser)
    assert p.extract_id("https://abkhazrealty.com/object/1234-dom-v-gagre/") == "1234"
    assert p.extract_id("https://abkhazrealty.com/object/1234e-house-in-gagra/") == "1234"
    assert p.extract_id("https://abkhazrealty.com/object/lot-77-kvartira/") == "lot-77"
    assert p.extract_id("https://abkhazrealty.com/about/") is None


def test_abkhaz_auto_ids():
    p = AbkhazAutoParser.__new__(AbkhazAutoParser)
    assert p.extract_id("https://abkhaz-auto.ru/transport/avto/toyota-camry-123456") == "123456"


def test_normalize_url():
    assert normalize_url("https://www.Abkhazrealty.com/object/12-x?utm_source=tg#top") == "https://abkhazrealty.com/object/12-x/"
    assert normalize_url("/object/5-y/", base="https://abkhazrealty.com/") == "https://abkhazrealty.com/object/5-y/"


def test_domains():
    assert domain_allowed("https://cdn.abkhazrealty.com/a.jpg", ["abkhazrealty.com"])
    assert not domain_allowed("https://abkhazrealty.com.evil.ru/a.jpg", ["abkhazrealty.com"])
    assert not is_safe_photo_url("http://abkhazrealty.com/a.jpg", ["abkhazrealty.com"])
    assert not is_safe_photo_url("javascript:alert(1)", ["abkhazrealty.com"])


def test_location_resolver(resolver):
    def name(text):
        i = resolver.resolve(text)
        return resolver.entries[i].name if i else None

    assert name("г. Сухуми, ул. Ленина") == "Сухум"
    assert name("Квартира в Гагре") == "Гагра"
    assert name("Очамчира") == "Очамчыра"
    assert name("Ткварчели") == "Ткуарчал"
    assert name("Гулрыпшский район, Бабушара") == "Бабышира"  # село конкретнее района
    assert name("в Гагрском районе") == "Гагрский район"
    assert name("Новый Афон") == "Новый Афон"
    assert name("Галерея искусств") is None  # «Гал» не совпадает с началом слова
    district = resolver.resolve("Гулрыпшский район")
    village = resolver.resolve("Бабышира")
    assert village in resolver.expand([district])


def test_vehicles():
    assert norm_make("мерседес") == "Mercedes-Benz"
    assert norm_make("TOYOTA") == "Toyota"
    assert split_make_model("Toyota Camry 2015, 2.5 AT") == ("Toyota", "Camry")
    assert split_make_model("Продаю ВАЗ 2107 2005 г") == ("Lada (ВАЗ)", "2107")


def test_parse_range():
    price = field_def("auto", "price")
    year = field_def("auto", "year")
    vol = field_def("auto", "volume")
    assert parse_range("500000-1500000", price) == (500000, 1500000)
    assert parse_range("от 1 000 000", price) == (1000000, None)
    assert parse_range("до 800000", price) == (None, 800000)
    assert parse_range("2018", year) == (2018, 2018)
    assert parse_range("1.6-2,5", vol) == (1.6, 2.5)
    assert parse_range("-", price) == (None, None)
    with pytest.raises(ValueError):
        parse_range("2000-1000", price)  # нижняя граница > верхней
    with pytest.raises(ValueError):
        parse_range("1800", year)  # вне разумных пределов
    with pytest.raises(ValueError):
        parse_range("abc", price)
    with pytest.raises(ValueError):
        parse_range("1" * 20, price)
    assert all(f.key for f in SCHEMA["property_rent"])


def test_parse_ru_date():
    d = parse_ru_date("Опубликовано 12.03.2026 в 14:20")
    assert (d.year, d.month, d.day, d.hour) == (2026, 3, 12, 14)
    d = parse_ru_date("5 мая 2026")
    assert (d.month, d.day) == (5, 5)
    assert parse_ru_date("нет даты") is None


def test_redact_and_hash():
    assert "123456789" not in redact("user 123456789 failed")
    assert "<token>" in redact("token 123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij")
    assert uid_hash(1) == uid_hash(1) and uid_hash(1) != uid_hash(2) and "1" != uid_hash(1)


def test_normalize_property_rent(resolver):
    raw = RawListing(
        url="https://abkhazrealty.com/object/55-kvartira-v-pitsunde/",
        category="property",
        external_id="55",
        title="2-комнатная квартира в Пицунде",
        description="Сдаётся на зиму. Звоните +7 940 111-22-33, сайт example.com",
        price_text="20 000 ₽ / месяц",
        attrs={"Тип аренды": "Зимовка", "Площадь": "54 м²", "Этаж": "3/5"},
        details_loaded=True,
    )
    n = normalize(raw, 1, resolver)
    assert n.category == "property_rent"
    assert n.prop["rent_type"] == "winter"
    assert n.prop["rooms"] == 2 and n.prop["property_type"] == "apartment"
    assert n.prop["floor"] == 3 and n.prop["floors_total"] == 5
    assert n.price_period == "month" and n.price_original == Decimal(20000) and n.currency == "RUB"
    assert resolver.entries[n.location_id].name == "Пицунда"
    assert "111-22-33" not in n.description


def test_normalize_missing_values_not_invented(resolver):
    raw = RawListing(url="https://abkhazrealty.com/object/56-dom/", category="property", external_id="56",
                     title="Дом", price_text=None, details_loaded=True)
    n = normalize(raw, 1, resolver)
    assert n.price_original is None and n.location_id is None and n.prop["rooms"] is None
    assert n.published_at is None
    assert n.unrecognized_location


def test_normalize_auto(resolver):
    raw = RawListing(
        url="https://abkhaz-auto.ru/transport/avto/123456", category="auto", external_id="123456",
        title="Toyota Camry 2016", price_text="$18 500",
        attrs={"Пробег": "120 тыс. км", "Кузов": "Седан", "Коробка": "Автомат", "Двигатель": "2.5 бензин", "Город": "Сухум"},
        details_loaded=True,
    )
    n = normalize(raw, 2, resolver)
    a = n.auto
    assert (a["make"], a["model"], a["year"], a["mileage"]) == ("Toyota", "Camry", 2016, 120000)
    assert a["body"] == "sedan" and a["transmission"] == "automatic" and a["engine"] == "petrol"
    assert a["engine_volume"] == Decimal("2.5") and a["vehicle_type"] == "car"
    assert n.currency == "USD"
