"""Реестр модулей-парсеров. Новый источник = новый модуль + строка здесь."""
from __future__ import annotations

from app.parsers.abkhaz_auto import AbkhazAutoParser
from app.parsers.abkhazrealty import AbkhazRealtyParser
from app.parsers.base import BaseParser

PARSERS: dict[str, type[BaseParser]] = {
    AbkhazAutoParser.code: AbkhazAutoParser,
    AbkhazRealtyParser.code: AbkhazRealtyParser,
}


def get_parser_class(code: str) -> type[BaseParser] | None:
    return PARSERS.get(code)
