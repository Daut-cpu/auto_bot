"""abkhaz-auto.ru: данные берутся из встроенного JSON страницы выдачи (фикстуры — реальные страницы,
урезанные до нескольких объявлений; телефоны, адреса и ID продавцов заменены заглушками)."""
from decimal import Decimal
from pathlib import Path

import httpx

from app.parsers.abkhaz_auto import AbkhazAutoParser
from app.parsers.http import PoliteHttpClient
from app.processing.normalize import normalize

FIX = Path(__file__).parent / "fixtures" / "abkhaz_auto"
AUTO = (FIX / "list_auto.html").read_text()
REALTY = (FIX / "list_realty.html").read_text()


def _parser(config=None, http=None) -> AbkhazAutoParser:
    return AbkhazAutoParser(http, config or {})


def _raws(html: str, section: dict):
    p = _parser()
    rows, nxt, total = p.page_rows(html)
    return [p.row_to_raw(r, section) for r in rows], nxt, total


def test_page_rows_from_embedded_data():
    rows, nxt, total = AbkhazAutoParser.page_rows(AUTO)
    assert [r["id"] for r in rows] == [2440707, 2440706, 2440702, 2440698]
    assert nxt == 2 and total == 12664
    assert AbkhazAutoParser.page_rows("<html>нет данных</html>") == ([], None, None)


def test_auto_row(resolver):
    raws, _, _ = _raws(AUTO, {"url": "https://abkhaz-auto.ru/transport/avto", "category": "auto"})
    r = raws[0]
    assert r.url == "https://abkhaz-auto.ru/ad/mercedes-benz-s-class-2015-6u5h3" and r.external_id == "2440707"
    assert r.details_loaded and r.list_signature and r.published_at.year == 2026
    assert r.location_text == "Сухум"
    assert all(u.startswith("https://sb.abkhaz-auto.ru/") for u in r.photos) and len(r.photos) == 3
    # ID продавца и маска телефона не попадают в данные
    blob = repr(r.__dict__)
    assert "00000000-0000-0000-0000-000000000000/" in blob  # только внутри URL фото (путь хранилища сайта)
    assert "contact_phone" not in blob and "••" not in blob and "user_id" not in blob
    n = normalize(r, 1, resolver)
    assert n.category == "auto" and n.price_original == Decimal(2100000) and n.currency == "RUB"
    assert n.auto["make"] == "Mercedes-Benz" and n.auto["model"] == "S-Class" and n.auto["year"] == 2015
    assert n.auto["mileage"] == 178000 and n.auto["transmission"] and n.auto["drive"]
    assert resolver.entries[n.location_id].name == "Сухум"
    masked = [normalize(x, 1, resolver).description for x in raws]
    assert not any("79400000000" in d for d in masked)


def test_realty_rows(resolver):
    raws, _, _ = _raws(REALTY, {"url": "https://abkhaz-auto.ru/nedvizhimost", "category": "property", "hints": {"deal": "sale"}})
    ns = [normalize(r, 1, resolver) for r in raws]
    assert all(n.category == "property_sale" for n in ns)
    land = ns[0]  # «Чанба 9 соток»
    assert land.prop["property_type"] == "land" and land.prop["area"] == Decimal(900)
    assert land.price_original == Decimal(3000000)
    house = ns[1]  # «Дом на Бзыби», Гагра
    assert house.prop["property_type"] == "house"
    flat = ns[2]
    assert flat.prop["property_type"] == "apartment" and flat.prop["rooms"] == 4 and flat.prop["floor"] == 8


def _client(routes: dict[str, tuple[int, str]]):
    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path + (("?" + request.url.query.decode()) if request.url.query else "")
        code, body = routes.get(key, routes.get(request.url.path, (404, "nf")))
        return httpx.Response(code, text=body)
    calls = []

    def logged(request):
        calls.append(str(request.url))
        return handler(request)
    return PoliteHttpClient("t", delay_sec=0, retries=0, transport=httpx.MockTransport(logged)), calls


SECTION = [{"url": "https://abkhaz-auto.ru/transport/avto", "category": "auto"}]


async def test_incremental_stop_when_nothing_new():
    http, calls = _client({"/robots.txt": (200, ""), "/transport/avto": (200, AUTO)})
    p = _parser({"sections": SECTION, "recheck_per_run": 0}, http)
    p.is_unchanged = lambda raw: True  # всё уже в базе
    res = await p.collect(lambda raw: False)
    await http.aclose()
    assert len(res.listings) == 4 and not res.complete and res.warmup_done
    assert sum("/transport/avto" in c for c in calls) == 1  # вторую страницу не запрашивали


async def test_pagination_not_supported_is_reported():
    # сайт игнорирует ?page=2 и отдаёт ту же первую страницу
    http, _ = _client({"/robots.txt": (200, ""), "/transport/avto": (200, AUTO)})
    p = _parser({"sections": SECTION, "recheck_per_run": 0}, http)
    p.is_unchanged = lambda raw: False
    batches = []

    async def on_batch(b):
        batches.append(len(b))
    p.on_batch = on_batch
    res = await p.collect(lambda raw: True)
    await http.aclose()
    assert len(res.listings) == 4 and batches == [4]
    assert any("pagination" in e for e in res.errors) and not res.warmup_done


async def test_recheck_marks_deleted_ads():
    http, _ = _client({"/robots.txt": (200, ""), "/transport/avto": (200, AUTO),
                       "/ad/alive-aaaaa": (200, "<html>ok</html>")})
    p = _parser({"sections": SECTION}, http)
    p.is_unchanged = lambda raw: True
    p.recheck_urls = ["https://abkhaz-auto.ru/ad/alive-aaaaa", "https://abkhaz-auto.ru/ad/gone-bbbbb"]
    res = await p.collect(lambda raw: False)
    await http.aclose()
    assert res.checked_urls == ["https://abkhaz-auto.ru/ad/alive-aaaaa"]
    assert res.gone_urls == ["https://abkhaz-auto.ru/ad/gone-bbbbb"]


async def test_run_parser_stores_and_rechecks(sm):
    """Через сервис ingest: объявления сохраняются, повторный проход не листает дальше 1-й страницы,
    удалённое на сайте объявление (404 при перепроверке) становится «снято»."""
    from sqlalchemy import select

    from app.db.models import Listing, ListingStatus, Source
    from app.services.ingest import run_parser

    page2 = REALTY.replace('"nextPage": 2', '"nextPage": 3')
    routes = {"/robots.txt": (200, ""), "/transport/avto": (200, AUTO),
              "/transport/avto?sort=date-desc&page=2": (200, page2)}
    for slug in ("chanba-9-sotok-8pm7x", "dom-na-bzybi-0n3n7"):
        routes[f"/ad/{slug}"] = (200, "<html>ok</html>")
    async with sm() as s:
        src = (await s.execute(select(Source).where(Source.code == "abkhaz_auto"))).scalar_one()
        http, calls = _client(routes)
        res, stats = await run_parser(s, src, _parser({"sections": SECTION, "recheck_per_run": 0}, http))
        await s.commit()
        await http.aclose()
        assert stats.found == 10 and len(calls) == 3  # robots + 2 страницы (3-й нет → 404 → стоп)
        rows = (await s.execute(select(Listing).where(Listing.source_id == src.id))).scalars().all()
        assert len(rows) == 10

        http, calls = _client(routes)
        res, stats = await run_parser(s, src, _parser({"sections": SECTION, "recheck_per_run": 50}, http))
        await s.commit()
        await http.aclose()
        assert stats.new == 0 and res.warmup_done
        assert sum("/transport/avto" in c for c in calls) == 1  # ничего нового → 2-ю страницу не листаем
        removed = (await s.execute(select(Listing).where(Listing.status == ListingStatus.REMOVED))).scalars().all()
        assert len(removed) == 4  # 4 были в выдаче, 2 открываются, 4 — 404 при перепроверке
