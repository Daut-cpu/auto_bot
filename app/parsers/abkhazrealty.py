"""abkhazrealty.com — агентство недвижимости (объекты LOT), раздел 2.1.

* Дата публикации на карточках не отображается → published_at = None, свежесть по first_seen_at.
* URL объекта: /object/{id}-{slug}/, варианты /object/{id}e-…/ и /object/lot-{number}-…/.
* Типы аренды: «Длительно», «Посуточно», «Зимовка».

Селекторы и разделы уточняются по результатам аудита; при изменении вёрстки
их можно переопределить в `sources.config` из админ-панели/БД без изменения кода.
"""
from __future__ import annotations

import re

from app.parsers.configurable import ConfigurableParser

_ID_RE = re.compile(r"/object/(lot-)?(\d+)(e)?(?:-|/|$)", re.I)


class AbkhazRealtyParser(ConfigurableParser):
    code = "abkhazrealty"
    name = "AbkhazRealty (abkhazrealty.com)"
    domains = ["abkhazrealty.com"]
    photo_domains = ["abkhazrealty.com"]
    default_interval_minutes = 10
    default_config = {
        "sections": [
            {"url": "https://abkhazrealty.com/", "category": "property"},
        ],
        "detail_url_pattern": r"abkhazrealty\.com/object/[^/?#]+/?$",
        "list_item": None,
        "list_fields": {},
        "next_page": "a[rel=next], .pagination a.next, a.next",
        "page_url_template": None,
        "max_pages": 50,
        "max_details_per_run": 150,
        "detail": {
            "title": ["h1"],
            "price": [".price", ".object-price", "[class*=price]"],
            "description": [".object-description", ".description", "[class*=descr]", "article"],
            "attrs": [".object-params", ".params", ".characteristics", "[class*=param]", "table"],
            "photos": [".gallery", ".object-gallery", ".fotorama", "[class*=gallery]", "[class*=slider]"],
            "location": [".object-location", "[class*=location]", "[class*=address]"],
        },
    }

    def extract_id(self, url: str) -> str | None:
        m = _ID_RE.search(url)
        if not m:
            return None
        lot, num, _e = m.groups()
        # «{id}e» считаем тем же объектом (вероятно, языковая версия) — проверить на аудите.
        return f"lot-{num}" if lot else num
