"""abkhaz-auto.ru — доска объявлений: транспорт и недвижимость.

При предварительном обследовании сайт не ответил на автоматический запрос (раздел 2.1).
Структура разделов и селекторы ниже — исходные предположения, уточняются на аудите
с IP выбранного хостинга. Блокировки не обходятся.
"""
from __future__ import annotations

import re

from app.parsers.configurable import ConfigurableParser


class AbkhazAutoParser(ConfigurableParser):
    code = "abkhaz_auto"
    name = "Abkhaz-Auto (abkhaz-auto.ru)"
    domains = ["abkhaz-auto.ru"]
    photo_domains = ["abkhaz-auto.ru"]
    default_interval_minutes = 10
    default_config = {
        "sections": [
            {"url": "https://abkhaz-auto.ru/transport/avto", "category": "auto"},
            {"url": "https://abkhaz-auto.ru/nedvizhimost", "category": "property"},
        ],
        "detail_url_pattern": r"abkhaz-auto\.ru/(?:transport|nedvizhimost)/[^?#]*?\d{3,}[^?#]*$",
        "list_item": None,
        "list_fields": {},
        "next_page": "a[rel=next], .pagination a.next, a.next, li.next a",
        "page_url_template": None,
        "max_pages": 30,
        "max_details_per_run": 150,
        "detail": {
            "title": ["h1"],
            "price": [".price", "[class*=price]"],
            "description": [".description", "[class*=descr]", "[itemprop=description]", "article"],
            "attrs": [".params", ".characteristics", "[class*=param]", "[class*=char]", "table"],
            "photos": [".gallery", "[class*=gallery]", "[class*=slider]", "[class*=photo]"],
            "date": [".date", "[class*=date]", "time"],
            "location": ["[class*=location]", "[class*=city]", "[class*=address]"],
        },
    }

    def extract_id(self, url: str) -> str | None:
        path = url.split("?", 1)[0].split("#", 1)[0]
        nums = re.findall(r"(\d{3,})", path)
        return nums[-1] if nums else None
