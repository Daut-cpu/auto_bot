"""Справочные значения и нормализация характеристик транспорта."""
from __future__ import annotations

import re

VEHICLE_TYPES = {
    "car": "Легковой",
    "suv": "Внедорожник",
    "truck": "Грузовой",
    "minibus": "Микроавтобус",
    "moto": "Мотоцикл",
    "special": "Спецтехника",
    "water": "Водный транспорт",
    "other": "Другое",
}

BODIES = {
    "sedan": "Седан",
    "hatchback": "Хэтчбек",
    "wagon": "Универсал",
    "suv": "Внедорожник",
    "coupe": "Купе",
    "minivan": "Минивэн",
    "pickup": "Пикап",
    "cabrio": "Кабриолет",
    "liftback": "Лифтбек",
    "van": "Фургон",
}

ENGINES = {"petrol": "Бензин", "diesel": "Дизель", "hybrid": "Гибрид", "electric": "Электро", "gas": "Газ"}
TRANSMISSIONS = {"manual": "Механика", "automatic": "Автомат", "robot": "Робот", "cvt": "Вариатор"}
DRIVES = {"fwd": "Передний", "rwd": "Задний", "awd": "Полный"}

_BODY_RULES = [
    ("sedan", r"седан|sedan"),
    ("hatchback", r"хэтчбек|хетчбек|hatch"),
    ("wagon", r"универсал|wagon"),
    ("suv", r"внедорожник|кроссовер|джип|suv"),
    ("coupe", r"купе|coupe"),
    ("minivan", r"минивэн|минивен|minivan"),
    ("pickup", r"пикап|pickup"),
    ("cabrio", r"кабриолет|cabrio"),
    ("liftback", r"лифтбек"),
    ("van", r"фургон"),
]
_VTYPE_RULES = [
    ("moto", r"мото|скутер|квадроцикл|питбайк"),
    ("truck", r"грузов|самосвал|тягач|камаз|газель"),
    ("minibus", r"микроавтобус|автобус"),
    ("water", r"лодк|катер|яхт|гидроцикл"),
    ("special", r"спецтехник|трактор|экскаватор|погрузчик"),
    ("suv", r"внедорожник|джип"),
]
_ENGINE_RULES = [
    ("diesel", r"дизел|diesel"),
    ("hybrid", r"гибрид|hybrid"),
    ("electric", r"электр|electric"),
    ("gas", r"газ\b|гбо|lpg"),
    ("petrol", r"бензин|petrol|gasoline"),
]
_TRANS_RULES = [
    ("cvt", r"вариатор|cvt"),
    ("robot", r"робот"),
    ("automatic", r"автомат|акпп|automatic|\bat\b"),
    ("manual", r"механик|мкпп|manual|\bmt\b"),
]
_DRIVE_RULES = [
    ("awd", r"полный|4wd|awd|4x4|4х4"),
    ("fwd", r"передн|fwd"),
    ("rwd", r"задн|rwd"),
]


def _match(rules: list[tuple[str, str]], text: str | None) -> str | None:
    if not text:
        return None
    t = text.lower()
    for code, pat in rules:
        if re.search(pat, t):
            return code
    return None


def norm_body(text: str | None) -> str | None:
    return _match(_BODY_RULES, text)


def norm_vehicle_type(text: str | None, body: str | None = None) -> str | None:
    vt = _match(_VTYPE_RULES, text)
    if vt:
        return vt
    if body == "suv":
        return "suv"
    if body:
        return "car"
    return None


def norm_engine(text: str | None) -> str | None:
    return _match(_ENGINE_RULES, text)


def norm_transmission(text: str | None) -> str | None:
    return _match(_TRANS_RULES, text)


def norm_drive(text: str | None) -> str | None:
    return _match(_DRIVE_RULES, text)


SEED_MAKES = [
    "Toyota", "Mercedes-Benz", "BMW", "Lada (ВАЗ)", "Volkswagen", "Honda", "Nissan", "Mitsubishi",
    "Hyundai", "Kia", "Lexus", "Audi", "Opel", "Ford", "Mazda", "Subaru", "Chevrolet", "Renault",
    "Skoda", "Land Rover", "Porsche", "Infiniti", "Suzuki", "Daewoo", "ГАЗ", "УАЗ", "Volvo",
    "Peugeot", "Citroen", "Chery", "Geely", "Haval", "Jeep", "Dodge", "Tesla",
]

_MAKE_ALIASES = {
    "мерседес": "Mercedes-Benz", "mercedes": "Mercedes-Benz", "мерс": "Mercedes-Benz", "benz": "Mercedes-Benz",
    "тойота": "Toyota", "бмв": "BMW", "ваз": "Lada (ВАЗ)", "лада": "Lada (ВАЗ)", "lada": "Lada (ВАЗ)",
    "vaz": "Lada (ВАЗ)", "фольксваген": "Volkswagen", "vw": "Volkswagen", "хонда": "Honda",
    "ниссан": "Nissan", "митсубиси": "Mitsubishi", "мицубиси": "Mitsubishi", "хендай": "Hyundai",
    "хундай": "Hyundai", "хёндэ": "Hyundai", "киа": "Kia", "лексус": "Lexus", "ауди": "Audi",
    "опель": "Opel", "форд": "Ford", "мазда": "Mazda", "субару": "Subaru", "шевроле": "Chevrolet",
    "рено": "Renault", "шкода": "Skoda", "ленд ровер": "Land Rover", "land-rover": "Land Rover",
    "range rover": "Land Rover", "порше": "Porsche", "инфинити": "Infiniti", "сузуки": "Suzuki",
    "део": "Daewoo", "дэу": "Daewoo", "gaz": "ГАЗ", "uaz": "УАЗ", "вольво": "Volvo", "пежо": "Peugeot",
    "ситроен": "Citroen", "чери": "Chery", "джили": "Geely", "хавал": "Haval", "джип": "Jeep",
    "додж": "Dodge", "тесла": "Tesla",
}


def norm_make(text: str | None, known: list[str] | None = None) -> str | None:
    """Приводит марку к справочному написанию. Неизвестная марка возвращается как есть (Title Case)."""
    if not text:
        return None
    t = re.sub(r"\s+", " ", text.strip()).lower()
    if not t:
        return None
    for alias in sorted(_MAKE_ALIASES, key=len, reverse=True):
        if t == alias or t.startswith(alias + " "):
            return _MAKE_ALIASES[alias]
    for make in sorted(known or SEED_MAKES, key=len, reverse=True):
        m = make.lower()
        if t == m or t.startswith(m + " ") or t.split(" (")[0] == m.split(" (")[0]:
            return make
    first = t.split(" ")[0]
    return first[:1].upper() + first[1:] if first else None


def split_make_model(title: str, known: list[str] | None = None) -> tuple[str | None, str | None]:
    """Выделяет марку и модель из заголовка вида «Toyota Camry 2015»."""
    if not title:
        return None, None
    t = re.sub(r"\s+", " ", title).strip()
    tl = t.lower()
    candidates: list[tuple[str, str]] = [(a, m) for a, m in _MAKE_ALIASES.items()]
    candidates += [(m.lower(), m) for m in (known or SEED_MAKES)]
    candidates += [(m.lower().split(" (")[0], m) for m in (known or SEED_MAKES)]
    for alias, make in sorted(candidates, key=lambda x: -len(x[0])):
        m = re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", tl)
        if m:
            rest = t[m.end():].strip(" ,-")
            model_m = re.match(r"([A-Za-zА-Яа-я0-9\-]+(?: [A-Za-zА-Яа-я0-9\-]+)?)", rest)
            model = None
            if model_m:
                cand = model_m.group(1)
                # не берём год / объём как модель
                parts = [p for p in cand.split(" ") if not re.fullmatch(r"(19|20)\d{2}|\d+[.,]\d", p)]
                model = parts[0] if parts else None
            return make, model
    return None, None
