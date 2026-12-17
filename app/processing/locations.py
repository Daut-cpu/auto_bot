"""Справочник локаций: исходные данные и распознавание (раздел 6.1).

Синоним, оканчивающийся на «*», означает совпадение по началу слова
(например, «гагрск*» → «Гагрский», «Гагрском районе»).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CITY, DISTRICT, VILLAGE = "city", "district", "village"

# (название, синонимы/формы)
SEED_CITIES: list[tuple[str, list[str]]] = [
    ("Сухум", ["Сухуми", "Сухуме", "Сухума", "Sukhum", "Sukhumi"]),
    ("Гагра", ["Гагры", "Гагре", "Гагру", "Gagra"]),
    ("Пицунда", ["Пицунде", "Пицунды", "Пицунду", "Pitsunda"]),
    ("Гудаута", ["Гудауте", "Гудауты", "Гудауту", "Gudauta"]),
    ("Новый Афон", ["Новом Афоне", "Нового Афона", "Н. Афон", "Н.Афон", "Афон", "Афоне", "New Athos"]),
    ("Очамчыра", ["Очамчира", "Очамчыре", "Очамчире", "Очамчиры", "Ochamchira"]),
    ("Гулрыпш", ["Гулрипши", "Гулрыпше", "Гульрипш", "Гульрипши", "Gulripsh"]),
    ("Ткуарчал", ["Ткварчели", "Ткуарчале", "Ткварчал", "Tkvarcheli"]),
    ("Гал", ["Гали", "Гале", "Gali"]),
]

# район: (название, синонимы, [(село, синонимы)])
SEED_DISTRICTS: list[tuple[str, list[str], list[tuple[str, list[str]]]]] = [
    ("Гагрский район", ["гагрск*"], [
        ("Цандрыпш", ["Гантиади", "Цандрипш"]),
        ("Гячрыпш", ["Леселидзе"]),
        ("Алахадзы", ["Алахадзе"]),
        ("Багрипш", ["Холодная речка", "Холодной речке"]),
        ("Лдзаа", ["Лидзава"]),
    ]),
    ("Гудаутский район", ["гудаутск*"], [
        ("Лыхны", []),
        ("Мюссера", ["Мюссере"]),
        ("Приморское", ["Приморском"]),
        ("Бзыпта", ["Бзыбь", "Бзыпь"]),
        ("Отхара", []),
        ("Ачандара", []),
        ("Хыпста", []),
    ]),
    ("Сухумский район", ["сухумск*"], [
        ("Эшера", ["Ешера", "Эшере", "Нижняя Эшера"]),
        ("Шрома", []),
        ("Гумиста", []),
        ("Каман", []),
    ]),
    ("Гулрыпшский район", ["гулрыпшск*", "гульрипшск*", "гулрипшск*"], [
        ("Бабышира", ["Бабушара", "Бабушере", "Бабышире"]),
        ("Агудзера", ["Агудзере"]),
        ("Мачара", ["Мачаре"]),
        ("Дранда", ["Дранде"]),
    ]),
    ("Очамчырский район", ["очамчырск*", "очамчирск*"], [
        ("Моква", []),
        ("Тамыш", []),
        ("Члоу", []),
        ("Кочара", []),
    ]),
    ("Ткуарчалский район", ["ткуарчалск*", "ткварчельск*"], [
        ("Акармара", []),
    ]),
    ("Гальский район", ["гальск*"], [
        ("Ачигвара", ["Ачигуара"]),
        ("Набакия", ["Набакиа"]),
    ]),
]

KIND_PRIORITY = {VILLAGE: 3, CITY: 2, DISTRICT: 1}


def _norm(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class LocationEntry:
    id: int
    name: str
    kind: str
    parent_id: int | None
    synonyms: list[str] = field(default_factory=list)


class LocationResolver:
    """Распознаёт локацию в тексте объявления по справочнику."""

    def __init__(self, entries: list[LocationEntry]):
        self.entries = {e.id: e for e in entries}
        self._exact: list[tuple[list[str], int]] = []  # (слова фразы, id)
        self._prefix: list[tuple[str, int]] = []
        for e in entries:
            for form in [e.name, *e.synonyms]:
                if form.endswith("*"):
                    self._prefix.append((_norm(form[:-1]), e.id))
                else:
                    words = _norm(form).split()
                    if words:
                        self._exact.append((words, e.id))
        # длинные фразы первыми
        self._exact.sort(key=lambda x: -len(x[0]))
        self._children: dict[int, list[int]] = {}
        for e in entries:
            if e.parent_id:
                self._children.setdefault(e.parent_id, []).append(e.id)

    def resolve(self, *texts: str | None) -> int | None:
        """Ищет по текстам в порядке приоритета; в пределах текста — наиболее конкретную локацию."""
        for text in texts:
            if not text:
                continue
            words = _norm(text).split()
            found: list[int] = []
            for phrase, loc_id in self._exact:
                n = len(phrase)
                for i in range(len(words) - n + 1):
                    if words[i:i + n] == phrase:
                        found.append(loc_id)
                        break
            for stem, loc_id in self._prefix:
                if any(w.startswith(stem) for w in words):
                    found.append(loc_id)
            if found:
                return max(found, key=lambda i: KIND_PRIORITY.get(self.entries[i].kind, 0))
        return None

    def expand(self, ids: list[int]) -> set[int]:
        """Выбор района включает его сёла (рекурсивно)."""
        result: set[int] = set()
        stack = list(ids)
        while stack:
            i = stack.pop()
            if i in result:
                continue
            result.add(i)
            stack.extend(self._children.get(i, []))
        return result

    def children(self, parent_id: int | None) -> list[LocationEntry]:
        if parent_id is None:
            return [e for e in self.entries.values() if e.parent_id is None]
        return [self.entries[i] for i in self._children.get(parent_id, [])]
