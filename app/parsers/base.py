"""Базовый интерфейс парсера. Каждый источник — отдельный модуль (раздел 1, 17)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from app.parsers.http import PoliteHttpClient


@dataclass
class RawListing:
    url: str
    category: str  # auto / property_sale / property_rent
    external_id: str | None = None
    title: str = ""
    description: str = ""
    price_text: str | None = None
    location_text: str | None = None
    address: str | None = None
    published_at: datetime | None = None  # только достоверная дата с сайта
    photos: list[str] = field(default_factory=list)
    attrs: dict[str, str] = field(default_factory=dict)  # «подпись → значение» как на сайте
    hints: dict[str, str] = field(default_factory=dict)  # подсказки парсера (тип объекта, тип аренды…)
    sold: bool = False
    details_loaded: bool = False
    # Отпечаток данных карточки в выдаче (заголовок/цена/локация): изменился → перезагрузить карточку
    list_signature: str | None = None


@dataclass
class ParseResult:
    listings: list[RawListing] = field(default_factory=list)
    # True — выдача пройдена полностью; только тогда отсутствующие объявления считаются «пропущенными»
    complete: bool = True
    errors: list[str] = field(default_factory=list)
    gone_urls: list[str] = field(default_factory=list)  # карточки с 404 / «продано»
    checked_urls: list[str] = field(default_factory=list)  # перепроверенные карточки: ещё на сайте
    # Явный признак завершения первичной загрузки (для инкрементальных парсеров); None — по complete
    warmup_done: bool | None = None


class BaseParser(ABC):
    code: str = ""
    name: str = ""
    domains: list[str] = []
    photo_domains: list[str] = []
    default_interval_minutes: int = 10
    default_config: dict = {}

    def __init__(self, http: PoliteHttpClient, config: dict | None = None):
        self.http = http
        self.config = {**self.default_config, **(config or {})}

    @abstractmethod
    async def collect(self, need_details: Callable[[RawListing], bool]) -> ParseResult:
        """Обойти выдачу источника.

        need_details(raw) → True, если для объявления нужно загрузить карточку
        (новое объявление или изменились данные из списка).
        """

    @abstractmethod
    def extract_id(self, url: str) -> str | None:
        """Идентификатор объявления на источнике из URL."""
