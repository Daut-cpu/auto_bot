import httpx
import pytest

from app.parsers.abkhazrealty import AbkhazRealtyParser
from app.parsers.http import PoliteHttpClient, RobotsDisallowedError, SourceBlockedError

LIST_1 = """<html><body>
<a href="/object/101-kvartira-v-gagre/">Квартира</a>
<a href="/object/102e-house/">House</a>
<a href="/object/lot-7-uchastok/">Участок</a>
<a href="/contacts/">Контакты</a>
<a rel="next" href="/page/2/">Далее</a>
</body></html>"""
LIST_2 = """<html><body><a href="/object/103-dom-v-sukhume/">Дом</a></body></html>"""

DETAIL = """<html><body><h1>2-комнатная квартира в Гагре</h1>
<div class="price">5 000 000 ₽</div>
<div class="object-description">Отличная квартира у моря.<br>Звоните +7 940 123-45-67</div>
<table><tr><td>Площадь</td><td>55 м²</td></tr><tr><td>Этаж</td><td>2/5</td></tr><tr><td>Город</td><td>Гагра</td></tr></table>
<div class="gallery"><a href="/upload/1.jpg"><img src="/upload/1_s.jpg"></a><img src="https://evil.example/x.jpg"><img src="/img/logo.png"></div>
<script>var phone="+79401234567"</script>
</body></html>"""


def transport(routes: dict[str, tuple[int, str]]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in routes:
            code, body = routes[path]
            return httpx.Response(code, text=body)
        if path.startswith("/object/"):
            return httpx.Response(200, text=DETAIL)
        return httpx.Response(404, text="not found")
    return httpx.MockTransport(handler)


def client(routes):
    return PoliteHttpClient("test-agent", delay_sec=0, retries=0, transport=transport(routes))


async def test_collect_pages_and_details():
    routes = {"/robots.txt": (200, "User-agent: *\nDisallow: /admin/"), "/": (200, LIST_1), "/page/2/": (200, LIST_2)}
    http = client(routes)
    parser = AbkhazRealtyParser(http, {})
    res = await parser.collect(lambda raw: True)
    await http.aclose()
    ids = sorted(r.external_id for r in res.listings)
    assert ids == ["101", "102", "103", "lot-7"]
    assert res.complete and not res.errors
    r = next(r for r in res.listings if r.external_id == "101")
    assert r.details_loaded and r.title.startswith("2-комнатная")
    assert r.price_text == "5 000 000 ₽"
    assert r.attrs["Площадь"] == "55 м²"
    assert r.photos == ["https://abkhazrealty.com/upload/1.jpg", "https://abkhazrealty.com/upload/1_s.jpg"]
    assert r.published_at is None  # на сайте нет даты — не выдумываем


async def test_details_skipped_when_not_needed():
    routes = {"/robots.txt": (404, ""), "/": (200, LIST_2)}
    http = client(routes)
    res = await AbkhazRealtyParser(http, {}).collect(lambda raw: False)
    await http.aclose()
    assert len(res.listings) == 1 and not res.listings[0].details_loaded


async def test_detail_404_marks_gone():
    routes = {"/robots.txt": (404, ""), "/": (200, LIST_2), "/object/103-dom-v-sukhume/": (404, "")}
    http = client(routes)
    res = await AbkhazRealtyParser(http, {}).collect(lambda raw: True)
    await http.aclose()
    assert res.gone_urls == ["https://abkhazrealty.com/object/103-dom-v-sukhume/"]


async def test_list_error_makes_pass_incomplete():
    routes = {"/robots.txt": (404, ""), "/": (200, LIST_1), "/page/2/": (500, "")}
    http = client(routes)
    res = await AbkhazRealtyParser(http, {}).collect(lambda raw: False)
    await http.aclose()
    assert not res.complete


async def test_blocked_source_not_bypassed():
    routes = {"/robots.txt": (404, ""), "/": (403, "Forbidden")}
    http = client(routes)
    with pytest.raises(SourceBlockedError):
        await AbkhazRealtyParser(http, {}).collect(lambda raw: True)
    await http.aclose()
    assert http.requests_made == 1  # без повторных «обходных» попыток


async def test_robots_disallow_respected():
    routes = {"/robots.txt": (200, "User-agent: *\nDisallow: /"), "/": (200, LIST_1)}
    http = client(routes)
    with pytest.raises(RobotsDisallowedError):
        await AbkhazRealtyParser(http, {}).collect(lambda raw: True)
    await http.aclose()


async def test_unreachable_source_is_failure():
    from app.parsers.configurable import SourceUnavailableError
    routes = {"/robots.txt": (404, ""), "/": (503, "")}
    http = client(routes)
    with pytest.raises(SourceUnavailableError):
        await AbkhazRealtyParser(http, {}).collect(lambda raw: True)
    await http.aclose()
