from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.parsers.abkhazrealty import AbkhazRealtyParser
from app.parsers.base import RawListing
from app.parsers.configurable import ConfigurableParser, SourceUnavailableError
from app.parsers.http import PoliteHttpClient, RobotsDisallowedError, SourceBlockedError
from app.processing.normalize import normalize

FIX = Path(__file__).parent / "fixtures" / "abkhazrealty"


# ---------------------------------------------------------------- общий механизм на синтетическом сайте
class DemoParser(ConfigurableParser):
    code = "demo"
    domains = ["example.test"]
    photo_domains = ["example.test"]
    default_config = {
        "sections": [{"url": "https://example.test/", "category": "property"}],
        "detail_url_pattern": r"example\.test/object/[^/?#]+/?$",
        "detail": {"title": ["h1"], "price": [".price"], "description": [".descr"], "photos": [".gallery"]},
    }

    def extract_id(self, url):
        return url.rstrip("/").rsplit("/", 1)[-1].split("-")[0]


LIST_1 = """<html><body>
<a href="/object/101-kvartira/">1</a><a href="/object/102-dom/">2</a><a href="/contacts/">c</a>
<a rel="next" href="/page/2/">Далее</a></body></html>"""
LIST_2 = """<html><body><a href="/object/103-dom/">3</a></body></html>"""
DETAIL = """<html><body><h1>2-комнатная квартира в Гагре</h1><div class="price">5 000 000 ₽</div>
<div class="descr">У моря.<br>Звоните +7 940 123-45-67</div>
<table><tr><td>Площадь</td><td>55 м²</td></tr><tr><td>Город</td><td>Гагра</td></tr></table>
<div class="gallery"><a href="/upload/1.jpg"><img src="/upload/1_s.jpg"></a><img src="https://evil.example/x.jpg"><img src="/img/logo.png"></div>
</body></html>"""


def transport(routes: dict[str, tuple[int, str]], default_detail: str | None = DETAIL):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in routes:
            code, body = routes[path]
            return httpx.Response(code, text=body)
        if default_detail and path.startswith(("/object/", "/rent/")):
            return httpx.Response(200, text=default_detail)
        return httpx.Response(404, text="not found")
    return httpx.MockTransport(handler)


def client(routes, default_detail: str | None = DETAIL):
    return PoliteHttpClient("test-agent", delay_sec=0, retries=0, transport=transport(routes, default_detail))


async def test_collect_pages_and_details():
    http = client({"/robots.txt": (200, "User-agent: *\nDisallow: /admin/"), "/": (200, LIST_1), "/page/2/": (200, LIST_2)})
    res = await DemoParser(http, {}).collect(lambda raw: True)
    await http.aclose()
    assert sorted(r.external_id for r in res.listings) == ["101", "102", "103"]
    assert res.complete and not res.errors
    r = res.listings[0]
    assert r.details_loaded and r.price_text == "5 000 000 ₽" and r.attrs["Площадь"] == "55 м²"
    assert r.photos == ["https://example.test/upload/1.jpg", "https://example.test/upload/1_s.jpg"]
    assert r.published_at is None


async def test_details_skipped_when_not_needed():
    http = client({"/robots.txt": (404, ""), "/": (200, LIST_2)})
    res = await DemoParser(http, {}).collect(lambda raw: False)
    await http.aclose()
    assert len(res.listings) == 1 and not res.listings[0].details_loaded


async def test_detail_404_marks_gone():
    http = client({"/robots.txt": (404, ""), "/": (200, LIST_2), "/object/103-dom/": (404, "")})
    res = await DemoParser(http, {}).collect(lambda raw: True)
    await http.aclose()
    assert res.gone_urls == ["https://example.test/object/103-dom/"]


async def test_list_error_makes_pass_incomplete():
    http = client({"/robots.txt": (404, ""), "/": (200, LIST_1), "/page/2/": (500, "")})
    res = await DemoParser(http, {}).collect(lambda raw: False)
    await http.aclose()
    assert not res.complete


async def test_blocked_source_not_bypassed():
    http = client({"/robots.txt": (404, ""), "/": (403, "Forbidden")})
    with pytest.raises(SourceBlockedError):
        await DemoParser(http, {}).collect(lambda raw: True)
    await http.aclose()
    assert http.requests_made == 1  # без повторных «обходных» попыток


async def test_robots_disallow_respected():
    http = client({"/robots.txt": (200, "User-agent: *\nDisallow: /"), "/": (200, LIST_1)})
    with pytest.raises(RobotsDisallowedError):
        await DemoParser(http, {}).collect(lambda raw: True)
    await http.aclose()


async def test_unreachable_source_is_failure():
    http = client({"/robots.txt": (404, ""), "/": (503, "")})
    with pytest.raises(SourceUnavailableError):
        await DemoParser(http, {}).collect(lambda raw: True)
    await http.aclose()


# ---------------------------------------------------------------- abkhazrealty.com на сохранённых страницах
def test_abkhazrealty_ids():
    p = AbkhazRealtyParser.__new__(AbkhazRealtyParser)
    assert p.extract_id("https://abkhazrealty.com/object/1234-dom-v-gagre/") == "1234"
    assert p.extract_id("https://abkhazrealty.com/object/2975e-kvartira-po-ul-voronova/") == "2975"
    assert p.extract_id("https://abkhazrealty.com/object/lot-1518-bolshaya-kvartira/") == "lot-1518"
    assert p.extract_id("https://abkhazrealty.com/object/lot-1515e-kvartira-na-turbaze/") == "lot-1515"
    assert p.extract_id("https://abkhazrealty.com/object/001a-2-k-kvartira-v-sinope/") == "001a"
    assert p.extract_id("https://abkhazrealty.com/rent/a903-2-k-kvartira-v-czentre/") == "rent:a903"
    assert p.extract_id("https://abkhazrealty.com/rent/lot-a1050-1-k-kvartira/") == "rent:lot-a1050"
    assert p.extract_id("https://abkhazrealty.com/rent/14738/") == "rent:14738"
    assert p.extract_id("https://abkhazrealty.com/kontakty/") is None


def _realty_client(pages: dict[str, str]):
    routes = {"/robots.txt": (200, "User-agent: *\nDisallow:")}
    routes.update({k: (200, v) for k, v in pages.items()})
    return client(routes, default_detail=(FIX / "object_sale.html").read_text())


async def test_abkhazrealty_list_and_pagination():
    lst = (FIX / "list_kvartira.html").read_text()
    http = _realty_client({"/realty/kvartira/": lst})
    cfg = {"sections": [{"url": "https://abkhazrealty.com/realty/kvartira/", "category": "property",
                         "hints": {"deal": "sale", "property_type": "apartment"}}]}
    res = await AbkhazRealtyParser(http, cfg).collect(lambda raw: False)
    await http.aclose()
    assert len(res.listings) == 12 and res.complete  # /page/2/ → 404 = конец выдачи
    first = res.listings[0]
    assert first.external_id == "1593" and first.list_signature and first.title.startswith("1593.")
    assert first.price_text == "260 000 ₽"
    assert len({r.list_signature for r in res.listings}) == 12


def _detail(name: str, hints: dict) -> RawListing:
    p = AbkhazRealtyParser.__new__(AbkhazRealtyParser)
    p.config = dict(AbkhazRealtyParser.default_config)
    raw = RawListing(url="https://abkhazrealty.com/object/x/", category="property", hints=dict(hints))
    return p.parse_detail((FIX / name).read_text(), raw)


def test_abkhazrealty_sale_detail(resolver):
    raw = _detail("object_sale.html", {"deal": "sale", "property_type": "apartment"})
    assert raw.title == "LOT 1518. Большая квартира с высокими потолками"
    assert raw.location_text == "Гулрыпшский район, Агудзера"
    assert raw.published_at is not None and (raw.published_at.day, raw.published_at.month) == (17, 12)
    assert raw.attrs["Площадь"] == "90 кв.м." and raw.attrs["Этаж"] == "1/3"
    assert len(raw.photos) == 10 and all(u.startswith("https://abkhazrealty.com/wp-content/") for u in raw.photos)
    n = normalize(raw, 1, resolver)
    assert n.category == "property_sale" and n.price_original == Decimal(6300000) and n.currency == "RUB"
    assert n.prop["rooms"] == 4 and n.prop["floor"] == 1 and n.prop["floors_total"] == 3 and n.prop["area"] == Decimal(90)
    assert resolver.entries[n.location_id].name == "Агудзера"
    assert "79400000000" not in n.description and "ID:" not in n.title


def test_abkhazrealty_rent_detail(resolver):
    raw = _detail("object_rent.html", {"deal": "rent", "property_type": "apartment"})
    n = normalize(raw, 1, resolver)
    assert n.category == "property_rent"
    assert n.prop["rent_type"] == "daily"  # «Аренда посуточно» в описании
    assert n.price_original == Decimal(7000) and n.price_period == "day"
    assert resolver.entries[n.location_id].name == "Сухум"
    assert n.prop["rooms"] == 2 and n.prop["area"] == Decimal(55)


def test_placeholder_price_and_land_area(resolver):
    raw = RawListing(url="https://abkhazrealty.com/rent/a129-dom/", category="property", hints={"deal": "rent", "property_type": "house"},
                     title="Дом на длительный срок", price_text="1 ₽", attrs={"Площадь": "1 кв.м."}, details_loaded=True)
    n = normalize(raw, 1, resolver)
    assert n.price_original is None and n.prop["area"] is None  # заглушки не считаются значениями
    land = RawListing(url="https://abkhazrealty.com/object/3241-uchastok/", category="property",
                      hints={"deal": "sale", "property_type": "land"}, title="Участок", attrs={"Площадь": "15 сот."}, details_loaded=True)
    assert normalize(land, 1, resolver).prop["area"] == Decimal(1500)


async def test_details_saved_in_batches_per_section():
    http = client({"/robots.txt": (200, ""), "/": (200, LIST_1), "/page/2/": (200, LIST_2)})
    p = DemoParser(http, {"save_batch_size": 2})
    batches: list[list[str]] = []

    async def on_batch(batch):
        batches.append([r.external_id for r in batch])

    p.on_batch = on_batch
    res = await p.collect(lambda raw: True)
    await http.aclose()
    assert batches == [["101", "102"], ["103"]]
    assert len(res.listings) == 3


async def test_detail_budget_shared_between_sections():
    list_a = '<a href="/object/201-a/">a</a><a href="/object/202-a/">a</a><a href="/object/203-a/">a</a>'
    list_b = '<a href="/object/301-b/">b</a><a href="/object/302-b/">b</a>'
    http = client({"/robots.txt": (200, ""), "/a/": (200, list_a), "/b/": (200, list_b)})
    cfg = {"sections": [{"url": "https://example.test/a/", "category": "property"},
                        {"url": "https://example.test/b/", "category": "property"}],
           "max_details_per_run": 3}
    res = await DemoParser(http, cfg).collect(lambda raw: True)
    await http.aclose()
    loaded = sorted(r.external_id for r in res.listings if r.details_loaded)
    assert loaded == ["201", "301", "302"]  # 1 карточка первому разделу, остаток 2 — второму
