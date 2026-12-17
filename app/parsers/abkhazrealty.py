"""abkhazrealty.com — агентство недвижимости (WordPress), раздел 2.1. Результаты аудита — docs/sources_audit.md.

* Выдача: продажа — /realty/{kvartira,dom,uchastok}/page/N/, аренда — /type/{kvartiri,doma}/page/N/;
  12 объектов на странице, сортировка не по дате → для статуса «снято» нужен полный проход.
* Карточка в выдаче (.cat_item): заголовок, локация, площадь, цена — по ним отслеживаются изменения.
* Объект: заголовок `.item h4` (без «ID: …»), локация `p.location span`, дата `p.attrs span:first-child`
  (дата публикации записи; раньше даты изменения в sitemap), цена `.item_description h5`,
  характеристики `.item_desc_item`, описание `.item_text`, фото `.item_top_slider img`.
* ID из URL: /object/{id}-…, /object/{id}e-…, /object/lot-{n}[e]-…, /object/001a-…, /rent/a903-…, /rent/lot-a1050-….
  Суффикс «e» у числового ID считается тем же объектом; объекты аренды — отдельное пространство (`rent:`).
* Тип аренды («Посуточно/Длительно/Зимовка») указывается в тексте описания.
"""
from __future__ import annotations

import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.parsers.base import RawListing
from app.parsers.configurable import ConfigurableParser
from app.parsers.html_utils import clean, node_text, parse_ru_date
from app.processing.urls import is_safe_photo_url

_URL_RE = re.compile(r"/(object|rent)/([^/?#]+)", re.I)

_SALE = {"deal": "sale"}
_RENT = {"deal": "rent"}


class AbkhazRealtyParser(ConfigurableParser):
    code = "abkhazrealty"
    name = "AbkhazRealty (abkhazrealty.com)"
    domains = ["abkhazrealty.com"]
    photo_domains = ["abkhazrealty.com"]
    # ~230 страниц выдачи за полный проход — частый обход создаёт заметную нагрузку на сайт агентства
    default_interval_minutes = 30
    default_config = {
        "sections": [
            {"url": "https://abkhazrealty.com/realty/kvartira/", "category": "property", "hints": {**_SALE, "property_type": "apartment"}},
            {"url": "https://abkhazrealty.com/realty/dom/", "category": "property", "hints": {**_SALE, "property_type": "house"}},
            {"url": "https://abkhazrealty.com/realty/uchastok/", "category": "property", "hints": {**_SALE, "property_type": "land"}},
            {"url": "https://abkhazrealty.com/type/kvartiri/", "category": "property", "hints": {**_RENT, "property_type": "apartment"}},
            {"url": "https://abkhazrealty.com/type/doma/", "category": "property", "hints": {**_RENT, "property_type": "house"}},
        ],
        "detail_url_pattern": r"abkhazrealty\.com/(?:object|rent)/[^/?#]+/?$",
        "list_item": ".cat_item",
        "list_fields": {"title": ".cat_body h5", "location": ".cat_body h6", "price": ".cat_body p", "signature": ".cat_body"},
        "next_page": None,
        "page_url_template": "{url}page/{n}/",
        "max_pages": 250,
        "max_details_per_run": 150,
        "request_delay_sec": 1.5,
        "use_page_date": True,
        "max_photos": 10,
    }

    def _next_page_url(self, tree, page_url, section):
        return None  # пагинация по шаблону /page/N/

    def extract_id(self, url: str) -> str | None:
        m = _URL_RE.search(url)
        if not m:
            return None
        kind, slug = m.group(1).lower(), m.group(2).lower()
        if slug.startswith("lot-"):
            token = "lot-" + slug.split("-")[1]
        else:
            token = slug.split("-")[0]
        token = re.sub(r"^(lot-)?([a-z]?\d+)e$", r"\1\2", token)  # 1515e / lot-1515e → тот же объект
        if not token:
            return None
        return f"rent:{token}" if kind == "rent" else token

    def parse_detail(self, html: str, raw: RawListing) -> RawListing:
        tree = HTMLParser(html)
        for junk in tree.css("script, style, noscript"):
            junk.decompose()
        item = tree.css_first(".item") or tree.body
        h4 = item.css_first("h4") if item else None
        if h4 is not None:
            for sp in h4.css("span"):
                sp.decompose()
            raw.title = node_text(h4) or raw.title
        loc = [node_text(s) for s in (item.css("p.location span") if item else [])]
        loc = [x for x in loc if x]
        if loc:
            raw.location_text = ", ".join(loc)
        if self.config.get("use_page_date", True):
            date_span = tree.css_first("p.attrs span")
            if date_span is not None:
                raw.published_at = parse_ru_date(node_text(date_span)) or raw.published_at
        price = tree.css_first(".item_description h5")
        if price is not None:
            raw.price_text = node_text(price)
        attrs: dict[str, str] = {}
        for p in tree.css(".item_desc_list .item_desc_item"):
            label = p.css_first("span")
            if label is not None:
                k = node_text(label).rstrip(":")
                label.decompose()
                v = node_text(p)
                if k and v:
                    attrs[k] = v
                continue
            t = node_text(p)
            if re.search(r"комнат|студи", t, re.I):
                attrs["Комнат"] = t
            elif re.search(r"этаж", t, re.I):
                attrs["Этаж"] = re.sub(r"\s*этаж.*$", "", t, flags=re.I)
        raw.attrs = {**raw.attrs, **attrs}
        text_node = tree.css_first(".item_text")
        if text_node is not None:
            paras = [clean(p.text(separator=" ")) for p in text_node.css("p")]
            raw.description = "\n".join(p for p in paras if p) or node_text(text_node)
        photos: list[str] = []
        for img in tree.css(".item_top_slider img"):
            src = img.attributes.get("src") or ""
            if src.startswith("https://") and src not in photos:
                photos.append(src)
        allowed = self.photo_domains or self.domains
        raw.photos = [u for u in photos if is_safe_photo_url(u, allowed)][: self.config.get("max_photos", 10)]
        raw.sold = bool(re.search(r"\b(продан[оа]?|сдан[оа]?|снят[оа]? с продажи)\b", raw.title, re.I))
        raw.details_loaded = True
        return raw
