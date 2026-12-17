"""Карточка объявления для Telegram (раздел 13). Весь спарсенный текст экранируется (15.3)."""
from __future__ import annotations

import html
import re
from datetime import datetime

from app.db.models import Category, Listing
from app.parsers.html_utils import MSK
from app.processing.locations import LocationResolver
from app.processing.normalize import PROPERTY_TYPES, RENT_TYPE_LABELS
from app.processing.prices import PERIOD_LABELS
from app.processing.urls import is_safe_photo_url, is_safe_source_url
from app.processing.vehicles import BODIES, DRIVES, ENGINES, TRANSMISSIONS, VEHICLE_TYPES

DESCRIPTION_LIMIT = 500
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096

# Домены/URL в тексте Telegram превращает в ссылки — «обезвреживаем» точки и схему.
_LINKLIKE = re.compile(r"(?i)\b(?:https?://|www\.)?(?:[\w-]+\.)+[a-zа-я]{2,}(?:/[^\s]*)?")


def defang_links(text: str) -> str:
    def repl(m: re.Match[str]) -> str:
        s = m.group(0)
        s = re.sub(r"(?i)https?://", "", s)
        return s.replace(".", "\u2024")  # «одноточечный лидер» — визуально точка, но не ссылка

    return _LINKLIKE.sub(repl, text)


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def safe_text(text: str | None) -> str:
    return esc(defang_links(text or ""))


def _fmt_date(dt: datetime) -> str:
    local = dt.astimezone(MSK)
    if local.hour == 0 and local.minute == 0 and local.second == 0:
        return local.strftime("%d.%m.%Y")  # на сайте только дата
    return local.strftime("%d.%m.%Y %H:%M")


def _num(v) -> str:
    return f"{int(v):,}".replace(",", " ")


def price_line(li: Listing) -> str | None:
    if li.price_original is None:
        return None
    rent = li.category == Category.PROPERTY_RENT
    unit = PERIOD_LABELS.get(li.price_period or "", "₽") if rent else "₽"
    if li.price_rub is not None:
        base = f"{_num(li.price_rub)} {unit}"
        if li.currency and li.currency != "RUB":
            return f"≈ {base} (пересчёт из {li.currency}: {_num(li.price_original)} {li.currency})"
        return base
    period = unit.replace("₽", "") if rent and li.price_period else ""
    return f"{_num(li.price_original)} {li.currency}{period} (курс недоступен, пересчёт позже)"


def characteristics(li: Listing) -> list[str]:
    out: list[str] = []
    if li.auto is not None:
        a = li.auto
        if a.vehicle_type:
            out.append(VEHICLE_TYPES.get(a.vehicle_type, a.vehicle_type))
        if a.year:
            out.append(f"{a.year} г.")
        if a.mileage is not None:
            out.append(f"пробег {a.mileage:,} км".replace(",", " "))
        if a.body:
            out.append(BODIES.get(a.body, a.body))
        if a.engine:
            out.append(ENGINES.get(a.engine, a.engine))
        if a.engine_volume:
            out.append(f"{a.engine_volume} л")
        if a.transmission:
            out.append(TRANSMISSIONS.get(a.transmission, a.transmission))
        if a.drive:
            out.append(f"привод: {DRIVES.get(a.drive, a.drive).lower()}")
    if li.prop is not None:
        p = li.prop
        if p.rent_type:
            out.append(RENT_TYPE_LABELS.get(p.rent_type, p.rent_type))
        if p.property_type:
            out.append(PROPERTY_TYPES.get(p.property_type, p.property_type))
        if p.rooms:
            out.append(f"{p.rooms}-комн.")
        if p.area:
            if p.property_type == "land":
                out.append(f"{(p.area / 100).normalize():f} сот.")
            else:
                out.append(f"{p.area.normalize():f} м²")
        if p.floor is not None:
            out.append(f"этаж {p.floor}" + (f"/{p.floors_total}" if p.floors_total else ""))
        elif p.floors_total:
            out.append(f"этажей: {p.floors_total}")
        if p.condition:
            out.append(p.condition[:40])
    return out


def build_card(li: Listing, resolver: LocationResolver, limit: int = MESSAGE_LIMIT) -> str:
    parts: list[str] = []
    title = li.title or (f"{li.auto.make or ''} {li.auto.model or ''}".strip() if li.auto else "") or "Объявление"
    parts.append(f"<b>{safe_text(title)}</b>")
    pl = price_line(li)
    if pl:
        parts.append(f"💰 {esc(pl)}")
    ch = characteristics(li)
    if ch:
        parts.append("ℹ️ " + safe_text(" · ".join(ch)))
    loc_parts = []
    if li.location_id and li.location_id in resolver.entries:
        loc_parts.append(resolver.entries[li.location_id].name)
    if li.address and li.address not in loc_parts:
        loc_parts.append(li.address)
    elif not loc_parts and li.location_raw:
        loc_parts.append(li.location_raw)
    if loc_parts:
        parts.append("📍 " + safe_text(", ".join(loc_parts)))
    if li.published_at:
        parts.append(f"📅 опубликовано {_fmt_date(li.published_at)}")
    else:
        parts.append(f"📅 обнаружено {_fmt_date(li.first_seen_at)}")

    src = li.source
    footer = [f"Источник: {esc(src.name)}"]
    if is_safe_source_url(li.url, list(src.domains or [])):
        footer.append(f'<a href="{esc(li.url)}">Открыть оригинал</a>')
    footer.append("Связаться с продавцом — на сайте источника")
    footer_text = "\n".join(footer)

    head = "\n".join(parts)
    desc = (li.description or "").strip()
    if desc:
        budget = min(DESCRIPTION_LIMIT, limit - len(head) - len(footer_text) - 20)
        if budget > 40:
            cut = desc if len(desc) <= budget else desc[: budget - 1].rsplit(" ", 1)[0] + "…"
            # экранирование увеличивает длину — подрезаем, пока не влезет
            while True:
                body = safe_text(cut)
                if len(head) + len(body) + len(footer_text) + 4 <= limit or len(cut) < 20:
                    break
                cut = cut[: int(len(cut) * 0.8)] + "…"
            return f"{head}\n\n{body}\n\n{footer_text}"
    return f"{head}\n\n{footer_text}"


def card_photos(li: Listing, max_photos: int) -> list[str]:
    allowed = list(li.source.photo_domains or li.source.domains or [])
    urls = [u for u in (li.photo_urls or []) if is_safe_photo_url(u, allowed)]
    return urls[: max(0, min(max_photos, 10))]
