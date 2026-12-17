"""Общие функции извлечения данных из HTML (селекторы задаются в конфигурации источника)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from app.processing.urls import is_safe_photo_url, normalize_url

MSK = timezone(timedelta(hours=3))  # часовой пояс Абхазии

_WS = re.compile(r"\s+")


def clean(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def node_text(node: Node | None, separator: str = " ") -> str:
    if node is None:
        return ""
    return clean(node.text(separator=separator, deep=True))


def first(tree: HTMLParser | Node, selectors: str | list[str] | None) -> Node | None:
    if not selectors:
        return None
    for sel in [selectors] if isinstance(selectors, str) else selectors:
        n = tree.css_first(sel)
        if n is not None:
            return n
    return None


def text_of(tree: HTMLParser | Node, selectors: str | list[str] | None) -> str:
    return node_text(first(tree, selectors))


def multiline_text(node: Node | None) -> str:
    if node is None:
        return ""
    for br in node.css("br"):
        br.replace_with("\n")
    raw = node.text(separator="\n", deep=True)
    lines = [clean(x) for x in raw.split("\n")]
    out, prev_blank = [], False
    for line in lines:
        if not line:
            if not prev_blank and out:
                out.append("")
            prev_blank = True
            continue
        out.append(line)
        prev_blank = False
    return "\n".join(out).strip()


_LABEL_VALUE = re.compile(r"^([А-Яа-яЁёA-Za-z][^:]{1,40}):\s*(.{1,200})$")


def extract_attrs(tree: HTMLParser | Node, container_selectors: list[str] | None = None) -> dict[str, str]:
    """Собирает пары «характеристика → значение» из dl/table/списков «Подпись: значение»."""
    roots: list[HTMLParser | Node] = []
    for sel in container_selectors or []:
        roots.extend(tree.css(sel))
    if not roots:
        roots = [tree]
    attrs: dict[str, str] = {}
    for root in roots:
        for dl in root.css("dl"):
            dts, dds = dl.css("dt"), dl.css("dd")
            for dt, dd in zip(dts, dds):
                k, v = node_text(dt).rstrip(":"), node_text(dd)
                if k and v:
                    attrs.setdefault(k, v)
        for tr in root.css("tr"):
            cells = tr.css("th, td")
            if len(cells) == 2:
                k, v = node_text(cells[0]).rstrip(":"), node_text(cells[1])
                if k and v and len(k) <= 50:
                    attrs.setdefault(k, v)
        for li in root.css("li, p, div.param, div.char, div.prop"):
            t = node_text(li)
            m = _LABEL_VALUE.match(t)
            if m:
                attrs.setdefault(clean(m.group(1)), clean(m.group(2)))
        # пары <span class=label>…</span><span class=value>…</span>
        for row in root.css("[class*='param'], [class*='char'], [class*='prop'], [class*='feature']"):
            spans = [c for c in row.iter() if c.tag in ("span", "div", "b", "strong")]
            if len(spans) == 2:
                k, v = node_text(spans[0]).rstrip(":"), node_text(spans[1])
                if k and v and len(k) <= 50 and len(v) <= 200:
                    attrs.setdefault(k, v)
    return attrs


_IMG_EXT = re.compile(r"\.(jpe?g|png|webp)(\?|$)", re.I)
_IMG_SKIP = re.compile(r"logo|icon|avatar|sprite|placeholder|no[-_]?photo|banner|watermark|\.svg", re.I)


def extract_photos(
    tree: HTMLParser | Node,
    base_url: str,
    allowed_domains: list[str],
    selectors: list[str] | None = None,
    limit: int = 10,
) -> list[str]:
    roots: list[HTMLParser | Node] = []
    for sel in selectors or []:
        roots.extend(tree.css(sel))
    if not roots:
        roots = [tree]
    urls: list[str] = []
    for root in roots:
        for a in root.css("a[href]"):
            href = a.attributes.get("href") or ""
            if _IMG_EXT.search(href):
                urls.append(href)
        for img in root.css("img"):
            for attr in ("data-full", "data-large", "data-src", "data-lazy", "data-original", "src"):
                v = img.attributes.get(attr)
                if v and not v.startswith("data:"):
                    urls.append(v)
                    break
    result: list[str] = []
    seen: set[str] = set()
    for u in urls:
        if _IMG_SKIP.search(u):
            continue
        full = urljoin(base_url, u.strip())
        if full.startswith("http://"):
            full = "https://" + full[len("http://"):]
        if not is_safe_photo_url(full, allowed_domains):
            continue
        key = normalize_url(full)
        if key in seen:
            continue
        seen.add(key)
        result.append(full)
        if len(result) >= limit:
            break
    return result


def find_links(tree: HTMLParser, base_url: str, pattern: re.Pattern[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        full = urljoin(base_url, href)
        if pattern.search(full):
            key = normalize_url(full)
            if key not in seen:
                seen.add(key)
                out.append(full)
    return out


_MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}


def parse_ru_date(text: str | None, now: datetime | None = None) -> datetime | None:
    """Разбор даты публикации: «12.03.2026», «12 марта 2026», «сегодня, 14:20», «вчера»."""
    if not text:
        return None
    now = now or datetime.now(MSK)
    t = text.lower()
    tm = re.search(r"(\d{1,2}):(\d{2})", t)
    hh, mm = (int(tm.group(1)), int(tm.group(2))) if tm else (0, 0)  # время не указано — не выдумываем
    if "сегодня" in t:
        d = now
    elif "вчера" in t:
        d = now - timedelta(days=1)
    else:
        m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", t)
        if m:
            day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            year += 2000 if year < 100 else 0
        else:
            m = re.search(r"(\d{1,2})\s+([а-я]+)\.?\s*(\d{4})?", t)
            if not m:
                return None
            month = next((v for k, v in _MONTHS.items() if m.group(2).startswith(k)), None)
            if month is None:
                return None
            day = int(m.group(1))
            year = int(m.group(3)) if m.group(3) else now.year
        try:
            d = datetime(year, month, day, tzinfo=MSK)
        except ValueError:
            return None
    try:
        result = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
    except ValueError:
        return None
    if result > now + timedelta(hours=1):  # дата в будущем недостоверна
        if "сегодня" not in t and not re.search(r"\d{4}", t):
            result = result.replace(year=result.year - 1)
        else:
            return None
    return result
