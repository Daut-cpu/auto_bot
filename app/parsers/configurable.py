"""Парсер HTML-сайтов, управляемый конфигурацией сопоставления полей.

Новый сайт обычно подключается подклассом с собственной конфигурацией
(разделы выдачи, шаблон ссылок на карточки, селекторы полей) без изменений ядра.
Конфигурацию можно переопределить в `sources.config` без изменения кода.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Callable
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.parsers.base import BaseParser, ParseResult, RawListing
from app.parsers.html_utils import (
    clean,
    extract_attrs,
    extract_photos,
    find_links,
    first,
    multiline_text,
    node_text,
    parse_ru_date,
    text_of,
)
from app.parsers.http import NotFoundError, RobotsDisallowedError, SourceBlockedError

log = logging.getLogger(__name__)

_PRICE_IN_TEXT = re.compile(
    r"(?:цена|стоимость)\s*[:\-]?\s*((?:от\s+)?[\d\s\u00a0.,]{2,}\s*(?:₽|руб\.?|р\.|\$|€|usd|eur|евро|долл\.?)"
    r"(?:\s*(?:/|в|за)\s*(?:сутки|сут\.?|месяц|мес\.?|сезон|ночь))?)",
    re.I,
)
_PRICE_BARE = re.compile(
    r"([\d][\d\s\u00a0.,]{2,}\s*(?:₽|руб\.?|\$|€)(?:\s*(?:/|в|за)\s*(?:сутки|сут\.?|месяц|мес\.?|сезон|ночь))?)",
    re.I,
)
_DATE_IN_TEXT = re.compile(
    r"(?:опубликовано|размещено|дата публикации|добавлено|дата размещения)\s*:?\s*"
    r"((?:сегодня|вчера|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}\s+[а-я]+\.?(?:\s+\d{4})?)(?:[,\s]+(?:в\s+)?\d{1,2}:\d{2})?)",
    re.I,
)
class SourceUnavailableError(Exception):
    pass


_SOLD = re.compile(r"\b(продан[оа]?|сдан[оа]?|снято с публикации|объявление (?:удалено|снято|неактуально)|в архиве)\b", re.I)


class ConfigurableParser(BaseParser):
    """Конфигурация (ключи default_config):

    sections: [{url, category, hints?, max_pages?}]
    detail_url_pattern: regex ссылки на карточку объявления
    list_item: CSS карточки в выдаче (необязательно)
    list_fields: {title, price, location, date} — CSS внутри карточки выдачи
    next_page: CSS ссылки «следующая страница»; page_url_template: "{url}?page={n}"
    detail: {title, price, description, attrs, photos, date, location, address, sold}
    max_details_per_run: лимит загрузок карточек за проход
    """

    def detail_pattern(self) -> re.Pattern[str]:
        return re.compile(self.config["detail_url_pattern"], re.I)

    # ---------------- выдача ----------------
    def parse_list_page(self, html: str, page_url: str, section: dict) -> tuple[list[RawListing], str | None]:
        tree = HTMLParser(html)
        pat = self.detail_pattern()
        items: list[RawListing] = []
        lf = self.config.get("list_fields") or {}
        cards = tree.css(self.config["list_item"]) if self.config.get("list_item") else []
        seen: set[str] = set()
        if cards:
            for card in cards:
                links = [urljoin(page_url, a.attributes.get("href") or "") for a in card.css("a[href]")]
                link = next((link for link in links if pat.search(link)), None)
                if not link or link in seen:
                    continue
                seen.add(link)
                raw = self._new_raw(link, section)
                raw.title = text_of(card, lf.get("title"))
                raw.price_text = text_of(card, lf.get("price")) or None
                raw.location_text = text_of(card, lf.get("location")) or None
                if lf.get("date"):
                    raw.published_at = parse_ru_date(text_of(card, lf.get("date")))
                sig_sel = lf.get("signature")
                sig_text = text_of(card, sig_sel) if sig_sel else node_text(card)
                raw.list_signature = hashlib.sha256(sig_text.encode()).hexdigest()
                items.append(raw)
        else:
            for link in find_links(tree, page_url, pat):
                items.append(self._new_raw(link, section))
        return items, self._next_page_url(tree, page_url, section)

    def _new_raw(self, link: str, section: dict) -> RawListing:
        return RawListing(
            url=link,
            category=section["category"],
            external_id=self.extract_id(link),
            hints=dict(section.get("hints") or {}),
        )

    def _next_page_url(self, tree: HTMLParser, page_url: str, section: dict) -> str | None:
        sel = self.config.get("next_page") or "a[rel=next], link[rel=next], .pagination a.next, a.next"
        n = first(tree, [s.strip() for s in sel.split(",")])
        if n is not None and n.attributes.get("href"):
            return urljoin(page_url, n.attributes["href"])
        return None

    # ---------------- карточка ----------------
    def parse_detail(self, html: str, raw: RawListing) -> RawListing:
        tree = HTMLParser(html)
        for junk in tree.css("script, style, noscript, header nav, footer"):
            junk.decompose()
        d = self.config.get("detail") or {}
        raw.title = text_of(tree, d.get("title") or ["h1"]) or raw.title
        price = text_of(tree, d.get("price")) if d.get("price") else ""
        body_text = node_text(tree.body) if tree.body else ""
        if not price:
            m = _PRICE_IN_TEXT.search(body_text) or _PRICE_BARE.search(body_text)
            price = m.group(1) if m else ""
        raw.price_text = clean(price) or raw.price_text
        raw.description = multiline_text(first(tree, d.get("description"))) if d.get("description") else raw.description
        raw.attrs = {**raw.attrs, **extract_attrs(tree, d.get("attrs"))}
        raw.photos = extract_photos(
            tree, raw.url, self.photo_domains or self.domains, d.get("photos"), limit=self.config.get("max_photos", 10)
        )
        date_text = text_of(tree, d.get("date")) if d.get("date") else ""
        if not date_text:
            m = _DATE_IN_TEXT.search(body_text)
            date_text = m.group(1) if m else ""
        if date_text:
            raw.published_at = parse_ru_date(date_text) or raw.published_at
        loc = text_of(tree, d.get("location")) if d.get("location") else ""
        if loc:
            raw.location_text = loc
        addr = text_of(tree, d.get("address")) if d.get("address") else ""
        if addr:
            raw.address = addr
        sold_text = text_of(tree, d.get("sold")) if d.get("sold") else raw.title
        raw.sold = bool(_SOLD.search(sold_text or ""))
        raw.hints.setdefault("page_text", body_text[:3000])
        raw.details_loaded = True
        return raw

    # ---------------- обход ----------------
    async def collect(self, need_details: Callable[[RawListing], bool]) -> ParseResult:
        """Обход по разделам: выдача раздела → карточки раздела.

        Загруженные карточки отдаются пачками в `self.on_batch` (если задан), чтобы найденное
        сохранялось по ходу прохода, а не только в конце: прерванный долгий проход не теряет работу.
        """
        result = ParseResult()
        by_url: dict[str, RawListing] = {}
        budget = int(self.config.get("max_details_per_run", 150))
        batch_size = int(self.config.get("save_batch_size", 20))
        on_batch = getattr(self, "on_batch", None)
        sections = list(self.config["sections"])
        for idx, section in enumerate(sections):
            # Бюджет карточек делится между разделами поровну (остаток переходит дальше): иначе при
            # первичной загрузке весь лимит уходит на первый раздел, а дома/участки/аренда ждут часами.
            section_budget = budget // (len(sections) - idx)
            section_items: list[RawListing] = []
            url: str | None = section["url"]
            max_pages = int(section.get("max_pages") or self.config.get("max_pages", 30))
            page = 1
            visited: set[str] = set()
            while url and url not in visited:
                visited.add(url)
                try:
                    html = await self.http.get_text(url)
                except (SourceBlockedError, RobotsDisallowedError):
                    raise
                except NotFoundError:
                    if page == 1:
                        result.complete = False
                        result.errors.append(f"section 404: {section['url']}")
                    break
                except Exception as e:  # сеть / 5xx — выдача не полная
                    result.complete = False
                    result.errors.append(f"list page error: {type(e).__name__}")
                    break
                items, next_url = self.parse_list_page(html, url, section)
                new_items = [i for i in items if i.url not in by_url]
                for i in new_items:
                    by_url[i.url] = i
                section_items.extend(new_items)
                if not new_items:
                    break
                page += 1
                if page > max_pages:
                    if next_url:
                        result.complete = False  # не дошли до конца выдачи
                    break
                if not next_url and self.config.get("page_url_template"):
                    next_url = self.config["page_url_template"].format(url=section["url"], n=page)
                url = next_url

            batch: list[RawListing] = []
            for raw in section_items:
                if not need_details(raw):
                    continue
                if section_budget <= 0:
                    raw.hints["details_deferred"] = "1"
                    continue
                section_budget -= 1
                budget -= 1
                try:
                    html = await self.http.get_text(raw.url)
                    self.parse_detail(html, raw)
                    batch.append(raw)
                except NotFoundError:
                    result.gone_urls.append(raw.url)
                    raw.hints["details_deferred"] = "1"
                except SourceBlockedError:
                    raise
                except Exception as e:
                    log.warning("detail page error %s: %s", self.code, type(e).__name__)
                    result.errors.append(f"detail error: {type(e).__name__}")
                    raw.hints["details_deferred"] = "1"
                if on_batch and len(batch) >= batch_size:
                    await on_batch(batch)
                    batch = []
            if on_batch and batch:
                await on_batch(batch)

        if not by_url and result.errors:
            # Ни одна страница выдачи не загрузилась — это сбой прохода, а не «пустой источник».
            raise SourceUnavailableError("; ".join(sorted(set(result.errors))))
        result.listings = list(by_url.values())
        return result
