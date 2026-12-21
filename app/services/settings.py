"""Настраиваемые администратором параметры (разделы 8.1, 16) — хранятся в app_settings."""
from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting


@dataclass(frozen=True)
class SettingDef:
    key: str
    default: object
    title: str
    lo: float | None = None
    hi: float | None = None
    kind: str = "int"  # int / str / bool


SETTINGS: list[SettingDef] = [
    # анти-абьюз (8.1)
    SettingDef("max_filters_per_user", 20, "Макс. фильтров на пользователя", 1, 500),
    SettingDef("actions_per_minute", 30, "Действий в минуту на пользователя", 5, 600),
    SettingDef("initial_search_cooldown_sec", 60, "Пауза первичного поиска по фильтру, сек", 0, 3600),
    SettingDef("max_text_input", 64, "Макс. длина текстового ввода", 8, 256),
    # уведомления
    SettingDef("initial_batch_size", 10, "Лимит первичной выдачи", 1, 30),
    SettingDef("photos_per_listing", 5, "Фото в карточке", 0, 10),
    SettingDef("global_send_rate", 25, "Глобальный лимит отправки, сообщ./сек", 1, 30),
    SettingDef("notify_burst_limit", 10, "Новых объявлений по фильтру за раз (остальные — по кнопке «Продолжить»)", 1, 50),
    SettingDef("notify_max_age_hours", 72, "Рассылать как новые только опубликованные не раньше, часов назад", 1, 720),
    SettingDef("max_new_notify_per_pass", 50, "Предохранитель: макс. новых к рассылке за проход источника", 5, 1000),
    # парсинг / статусы
    SettingDef("missed_passes_to_remove", 3, "Проходов без объявления до «снято»", 1, 50),
    SettingDef("stuck_run_minutes", 15, "Проход парсера считается зависшим, если столько минут нет запросов к сайту", 5, 240),
    # хранение (раздел 20)
    SettingDef("listing_keep_after_removed_days", 7, "Хранить снятые объявления, дней", 0, 7),
    SettingDef("listing_max_age_days", 90, "Макс. срок контента объявления, дней", 1, 90),
    SettingDef("registry_retention_days", 180, "Срок реестра идентификаторов, дней", 1, 180),
    SettingDef("bot_blocked_retention_days", 180, "Удалять заблокировавших бота через, дней", 1, 180),
    SettingDef("admin_audit_retention_days", 90, "Срок журнала администратора, дней", 1, 90),
    SettingDef("cleanup_interval_minutes", 60, "Интервал очистки, мин", 5, 60),
    # валюты (раздел 12)
    SettingDef("currency_source_url", "https://www.cbr-xml-daily.ru/daily_json.js", "Источник курса", kind="str"),
    SettingDef("currency_refresh_hours", 24, "Обновление курса, часов", 1, 168),
    SettingDef("currency_max_age_days", 3, "Макс. возраст курса, дней", 1, 3),
]
SETTINGS_BY_KEY = {s.key: s for s in SETTINGS}

_cache: dict[str, object] = {}
_cache_at: float = 0.0
_TTL = 15.0


async def load_all(session: AsyncSession, force: bool = False) -> dict[str, object]:
    global _cache, _cache_at
    if not force and _cache and time.monotonic() - _cache_at < _TTL:
        return _cache
    rows = (await session.execute(select(AppSetting))).scalars().all()
    stored = {r.key: r.value.get("v") for r in rows}
    _cache = {s.key: stored.get(s.key, s.default) for s in SETTINGS}
    _cache_at = time.monotonic()
    return _cache


async def get(session: AsyncSession, key: str):
    return (await load_all(session))[key]


def validate(key: str, raw: str) -> object:
    d = SETTINGS_BY_KEY[key]
    if d.kind == "str":
        v = raw.strip()
        if not v or len(v) > 300:
            raise ValueError("Пустое или слишком длинное значение")
        if key == "currency_source_url" and not v.startswith("https://"):
            raise ValueError("Нужен https-URL")
        return v
    try:
        n = int(raw.strip())
    except ValueError as e:
        raise ValueError("Нужно целое число") from e
    if (d.lo is not None and n < d.lo) or (d.hi is not None and n > d.hi):
        raise ValueError(f"Допустимо от {int(d.lo)} до {int(d.hi)}")
    return n


async def set_value(session: AsyncSession, key: str, value: object) -> None:
    global _cache_at
    stmt = insert(AppSetting).values(key=key, value={"v": value})
    stmt = stmt.on_conflict_do_update(index_elements=[AppSetting.key], set_={"value": {"v": value}})
    await session.execute(stmt)
    _cache_at = 0.0


def invalidate() -> None:
    global _cache_at
    _cache_at = 0.0
