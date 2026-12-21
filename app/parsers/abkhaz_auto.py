"""abkhaz-auto.ru — доска объявлений (Next.js): авто и недвижимость. Результаты аудита — docs/sources_audit.md.

* Выдача отсортирована по дате (`sort=date-desc`, 20 объявлений на странице). Страница уже содержит
  структурированные данные объявлений (поток React Server Components `self.__next_f.push`, объект
  `initialPage.rows`): цена, валюта, характеристики, город/район, фото, дата публикации, статус.
  Поэтому отдельные карточки объявлений не загружаются — одна страница выдачи = 20 объявлений.
* CSS-классы на сайте хешированы (`_4JOhpG_rcard`) и меняются при обновлении сайта, поэтому HTML-разметка
  не используется — только данные.
* Проход инкрементальный: страницы листаются, пока на них есть новые/изменившиеся объявления.
  Выдача огромная (>12 тыс. авто), полный проход не делается → «снято» определяется перепроверкой
  страниц ранее найденных объявлений (404 → снято), `recheck_per_run` за проход.
* Не сохраняются: ID продавца (`user_id`), маска телефона (`contact_phone_mask`), просмотры. Контакты
  в описании маскируются при нормализации.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from typing import Callable

from app.parsers.base import BaseParser, ParseResult, RawListing
from app.parsers.configurable import SourceUnavailableError
from app.parsers.http import NotFoundError, RobotsDisallowedError, SourceBlockedError
from app.processing.prices import RENT_DAILY, RENT_LONG
from app.processing.urls import is_safe_photo_url

log = logging.getLogger(__name__)

BASE = "https://abkhaz-auto.ru"

REGIONS = {
    "sukhum": "Сухум",
    "gagra": "Гагра",
    "pitsunda": "Пицунда",
    "gudauta": "Гудаута",
    "novy-afon": "Новый Афон",
    "gulrypsh": "Гулрыпш",
    "ochamchyra": "Очамчыра",
    "tkuarchal": "Ткуарчал",
    "gal": "Гал",
}

_CURRENCY_SIGN = {"RUB": "₽", "USD": "$", "EUR": "€"}

# ключ данных сайта → (подпись для нормализатора, единица)
_AUTO_ATTRS = {
    "transport_type": ("Тип транспорта", ""),
    "brand": ("Марка", ""),
    "model": ("Модель", ""),
    "year": ("Год выпуска", ""),
    "mileage_km": ("Пробег", " км"),
    "body_type": ("Тип кузова", ""),
    "fuel": ("Двигатель", ""),
    "engine_l": ("Объём", " л"),
    "transmission": ("КПП", ""),
    "drive": ("Привод", ""),
    "wheel": ("Руль", ""),
    "color": ("Цвет", ""),
    "condition": ("Состояние", ""),
    "customs": ("Растаможка", ""),
}
_PROPERTY_ATTRS = {
    "deal_type": ("Тип сделки", ""),
    "property_type": ("Тип объекта", ""),
    "rooms": ("Комнат", ""),
    "area_building_sqm": ("Площадь", " м²"),
    "area_sqm": ("Площадь", " м²"),
    "area_land_sotki": ("Площадь участка", " сот."),
    "floor": ("Этаж", ""),
    "total_floors": ("Этажность", ""),
    "condition": ("Ремонт", ""),
    "materials": ("Материал стен", ""),
    "year_built": ("Год постройки", ""),
}
# В подпись изменений входят только данные объявления (без просмотров, «поднятий» и т. п.)
_SIGNATURE_KEYS = ("title", "description", "price", "currency", "region_slug", "district", "address", "attrs", "status")
_PRIVATE_ATTRS = {"contact_phone_mask", "contact_phone", "phone", "email", "telegram", "whatsapp"}

_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', re.S)
_AD_URL_RE = re.compile(r"abkhaz-auto\.ru/ad/([a-z0-9-]+)/?$", re.I)


class AbkhazAutoParser(BaseParser):
    code = "abkhaz_auto"
    name = "Abkhaz-Auto (abkhaz-auto.ru)"
    domains = ["abkhaz-auto.ru"]
    photo_domains = ["abkhaz-auto.ru"]  # фото на sb.abkhaz-auto.ru (поддомен)
    default_interval_minutes = 10
    default_config = {
        "sections": [
            {"url": f"{BASE}/transport/avto", "category": "auto"},
            {"url": f"{BASE}/nedvizhimost", "category": "property", "hints": {"deal": "sale"}},
            {"url": f"{BASE}/nedvizhimost/snyat", "category": "property", "hints": {"deal": "rent", "rent_type": RENT_LONG}},
            {"url": f"{BASE}/nedvizhimost/posutochno", "category": "property", "hints": {"deal": "rent", "rent_type": RENT_DAILY}},
        ],
        "page_url_template": "{url}?sort=date-desc&page={n}",
        # первичная загрузка: до 50 страниц (1000 объявлений) на раздел; дальше — пока есть новые
        "max_pages": 50,
        "request_delay_sec": 2.0,
        "recheck_per_run": 20,
        "max_photos": 10,
    }

    # Задаётся сервисом ingest: True, если объявление уже есть в базе и не изменилось.
    is_unchanged: Callable[[RawListing], bool] | None = None
    # Задаётся сервисом ingest: страницы ранее найденных объявлений для проверки «не снято ли».
    recheck_urls: list[str] = []

    def extract_id(self, url: str) -> str | None:
        return None  # ID берётся из данных выдачи (числовой id объявления)

    # ---------------- разбор ----------------
    @staticmethod
    def rsc_text(html: str) -> str:
        parts = []
        for chunk in _PUSH_RE.findall(html):
            try:
                parts.append(json.loads(chunk))
            except ValueError:
                continue
        return "".join(parts)

    @classmethod
    def page_rows(cls, html: str) -> tuple[list[dict], int | None, int | None]:
        """(объявления, номер следующей страницы, всего) из встроенных данных страницы выдачи."""
        data = cls.rsc_text(html)
        i = data.find('"initialPage":')
        if i < 0:
            return [], None, None
        try:
            page, _ = json.JSONDecoder().raw_decode(data, i + len('"initialPage":'))
        except ValueError:
            return [], None, None
        rows = [r for r in page.get("rows") or [] if isinstance(r, dict) and r.get("id") and r.get("slug")]
        nxt = page.get("nextPage")
        return rows, (int(nxt) if isinstance(nxt, int) else None), page.get("total")

    def row_to_raw(self, row: dict, section: dict) -> RawListing:
        category = section["category"]
        raw = RawListing(
            url=f"{BASE}/ad/{row['slug']}",
            category=category,
            external_id=str(row["id"]),
            hints=dict(section.get("hints") or {}),
        )
        raw.title = (row.get("title") or "").strip()
        raw.description = (row.get("description") or "").strip()
        price, cur = row.get("price"), (row.get("currency") or "RUB").upper()
        if isinstance(price, (int, float)) and price > 0:
            raw.price_text = f"{int(price)} {_CURRENCY_SIGN.get(cur, cur)}"
        if cur in ("RUB", "USD", "EUR"):
            raw.hints["default_currency"] = cur
        city = REGIONS.get(row.get("region_slug") or "")
        raw.location_text = ", ".join(x for x in (row.get("district"), city) if x) or None
        raw.address = (row.get("address") or "").strip() or None
        attrs = row.get("attrs") or {}
        mapping = _AUTO_ATTRS if category == "auto" else _PROPERTY_ATTRS
        for key, (label, unit) in mapping.items():
            v = attrs.get(key, row.get(key))
            if v is None or v == "" or key in _PRIVATE_ATTRS:
                continue
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            raw.attrs.setdefault(label, f"{v}{unit}")
        deal = str(attrs.get("deal_type") or "").lower()
        if category == "property" and "deal" not in raw.hints and deal:
            raw.hints["deal"] = "rent" if ("аренд" in deal or "посуточ" in deal or "сним" in deal) else "sale"
        photos = sorted((p for p in row.get("photos") or [] if isinstance(p, dict)), key=lambda p: p.get("position") or 0)
        raw.photos = [
            p["url"] for p in photos if isinstance(p.get("url"), str) and is_safe_photo_url(p["url"], self.photo_domains)
        ][: int(self.config.get("max_photos", 10))]
        raw.published_at = _iso(row.get("published_at")) or _iso(row.get("created_at"))
        raw.sold = (row.get("status") or "active") != "active"
        sig = json.dumps({k: row.get(k) for k in _SIGNATURE_KEYS}, ensure_ascii=False, sort_keys=True, default=str)
        raw.list_signature = hashlib.sha256((sig + "|" + "|".join(raw.photos)).encode()).hexdigest()
        raw.details_loaded = True
        return raw

    # ---------------- обход ----------------
    async def collect(self, need_details: Callable[[RawListing], bool]) -> ParseResult:
        result = ParseResult(complete=False)  # выдача не проходится целиком → «снято» только по перепроверке
        by_url: dict[str, RawListing] = {}
        unchanged = self.is_unchanged or (lambda raw: not need_details(raw))
        max_pages = int(self.config.get("max_pages", 50))
        on_batch = getattr(self, "on_batch", None)
        all_caught_up = True
        for section in self.config["sections"]:
            page, url = 1, section["url"]
            first_ids: set[str] | None = None
            caught_up = False
            while url:
                try:
                    html = await self.http.get_text(url)
                except (SourceBlockedError, RobotsDisallowedError):
                    raise
                except NotFoundError:
                    if page == 1:
                        result.errors.append(f"section 404: {section['url']}")
                    break
                except Exception as e:
                    result.errors.append(f"list page error: {type(e).__name__}")
                    break
                rows, next_page, _total = self.page_rows(html)
                if not rows:
                    if page == 1:
                        result.errors.append(f"no listing data on page: {section['url']}")
                    break
                raws = [self.row_to_raw(r, section) for r in rows]
                ids = {r.external_id for r in raws}
                if first_ids is None:
                    first_ids = ids
                elif ids == first_ids:
                    # сайт не понял параметр страницы и вернул первую — дальше не листаем
                    result.errors.append(f"pagination not supported: {section['url']}")
                    break
                fresh = [r for r in raws if r.url not in by_url]
                for r in fresh:
                    by_url[r.url] = r
                changed = [r for r in fresh if not unchanged(r)]
                if on_batch and changed:
                    await on_batch(changed)
                if not changed or not next_page or next_page <= page:
                    caught_up = True  # дальше только уже известные объявления (или выдача закончилась)
                    break
                if page >= max_pages:
                    break
                page = next_page
                url = self.config["page_url_template"].format(url=section["url"], n=page)
            all_caught_up = all_caught_up and caught_up

        if not by_url and result.errors:
            raise SourceUnavailableError("; ".join(sorted(set(result.errors))))

        # Перепроверка ранее найденных: страница удалена (404) → объявление снято
        seen = {u.rstrip("/") for u in by_url}
        for url in list(self.recheck_urls or [])[: int(self.config.get("recheck_per_run", 20))]:
            url = url.rstrip("/")  # канонический адрес на сайте — без «/» в конце
            if not _AD_URL_RE.search(url) or url in seen:
                continue  # объявление только что было в выдаче — оно на сайте
            try:
                await self.http.get_text(url)
                result.checked_urls.append(url)
            except NotFoundError:
                result.gone_urls.append(url)
            except SourceBlockedError:
                raise
            except Exception as e:
                log.warning("recheck error %s: %s", self.code, type(e).__name__)
        result.listings = list(by_url.values())
        # Первичная загрузка завершена, когда во всех разделах дошли до уже известных объявлений
        result.warmup_done = all_caught_up and not result.errors
        return result


def _iso(v) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None

