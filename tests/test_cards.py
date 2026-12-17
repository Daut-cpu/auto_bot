from datetime import datetime, timezone
from decimal import Decimal

from app.db.models import AutoDetails, Listing, PropertyDetails, Source
from app.services.cards import CAPTION_LIMIT, build_card, card_photos, defang_links


def make_listing(**kw) -> Listing:
    src = Source(id=1, code="abkhazrealty", name="AbkhazRealty", domains=["abkhazrealty.com"], photo_domains=["abkhazrealty.com"])
    li = Listing(
        id=1, source_id=1, url=kw.get("url", "https://abkhazrealty.com/object/1-x/"), url_hash="h", fingerprint="f",
        category=kw.get("category", "property_rent"), title=kw.get("title", "Квартира"), description=kw.get("description", ""),
        price_original=kw.get("price", Decimal(3000)), currency=kw.get("currency", "RUB"), price_rub=kw.get("price_rub", Decimal(3000)),
        price_period=kw.get("period", "day"), location_id=None, location_raw="Гагра",
        published_at=kw.get("published_at"), first_seen_at=datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc),
        photo_urls=kw.get("photos", []), photo_file_ids=[],
    )
    li.source = src
    li.prop = PropertyDetails(property_type="apartment", rooms=2, rent_type="daily")
    li.auto = None
    return li


def test_html_from_source_is_escaped(resolver):
    li = make_listing(title='<b>Bold</b><a href="https://evil.example">x</a>', description="<script>alert(1)</script> смотрите evil.example/promo")
    card = build_card(li, resolver)
    assert "<script>" not in card and "&lt;script&gt;" in card
    assert '<a href="https://evil.example">' not in card
    # ссылки из описания не кликабельны
    assert "evil.example/promo" not in card
    # единственная активная ссылка — оригинал на домене источника
    assert card.count("<a href=") == 1
    assert '<a href="https://abkhazrealty.com/object/1-x/">' in card


def test_foreign_domain_original_not_linked(resolver):
    li = make_listing(url="https://phishing.example/object/1/")
    assert "<a href=" not in build_card(li, resolver)


def test_dates_labeled(resolver):
    assert "обнаружено" in build_card(make_listing(), resolver)
    card = build_card(make_listing(published_at=datetime(2026, 5, 30, 10, 0, tzinfo=timezone.utc)), resolver)
    assert "опубликовано 30.05.2026" in card


def test_price_with_period_and_currency(resolver):
    assert "3 000 ₽/сутки" in build_card(make_listing(), resolver)
    card = build_card(make_listing(category="property_sale", price=Decimal(50000), currency="USD", price_rub=Decimal(4500000), period=None), resolver)
    assert "≈ 4 500 000 ₽" in card and "пересчёт из USD" in card
    card = build_card(make_listing(category="property_sale", price=Decimal(50000), currency="USD", price_rub=None, period=None), resolver)
    assert "50 000 USD" in card


def test_caption_limit_and_description_cut(resolver):
    li = make_listing(description="Очень длинное описание & <тег> " * 200)
    card = build_card(li, resolver, CAPTION_LIMIT)
    assert len(card) <= CAPTION_LIMIT
    full = build_card(li, resolver)
    assert len(full) < 1500  # описание обрезано до ~500 символов


def test_photo_filtering():
    li = make_listing(photos=[
        "https://abkhazrealty.com/upload/1.jpg", "http://abkhazrealty.com/upload/2.jpg",
        "https://evil.example/3.jpg", "https://img.abkhazrealty.com/4.jpg",
    ])
    assert card_photos(li, 5) == ["https://abkhazrealty.com/upload/1.jpg", "https://img.abkhazrealty.com/4.jpg"]
    assert card_photos(li, 1) == ["https://abkhazrealty.com/upload/1.jpg"]


def test_defang():
    assert "." not in defang_links("site.ru")
    assert "https://" not in defang_links("https://a.b.com/x")


def test_auto_card(resolver):
    li = make_listing(category="auto", period=None)
    li.prop = None
    li.auto = AutoDetails(make="Toyota", model="Camry", year=2016, mileage=120000, body="sedan", transmission="automatic")
    card = build_card(li, resolver)
    assert "2016 г." in card and "пробег 120 000 км" in card and "Седан" in card
