"""Характеристики автомобиля из текста карточки (Дром и Авито) и фильтры по ним."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..avito.parser import Listing

GEARBOX = {
    "auto": ("АКПП", re.compile(r"\bакпп\b|\bat\b|автомат", re.I)),
    "manual": ("Механика", re.compile(r"\bмкпп\b|\bmt\b|механ", re.I)),
    "robot": ("Робот", re.compile(r"робот|\bamt\b|\bdsg\b|\brt\b", re.I)),
    "cvt": ("Вариатор", re.compile(r"вариатор|\bcvt\b", re.I)),
}
FUEL = {
    "petrol": ("Бензин", re.compile(r"бензин", re.I)),
    "diesel": ("Дизель", re.compile(r"дизел", re.I)),
    "hybrid": ("Гибрид", re.compile(r"гибрид", re.I)),
    "electro": ("Электро", re.compile(r"электро|электри|\bev\b", re.I)),
    "gas": ("Газ", re.compile(r"\bгаз\b|гбо|lpg", re.I)),
}
DRIVE = {
    "front": ("Передний", re.compile(r"передн|\bfwd\b", re.I)),
    "rear": ("Задний", re.compile(r"задн|\brwd\b", re.I)),
    "4wd": ("Полный", re.compile(r"полн|\b4wd\b|\bawd\b|4x4|4х4", re.I)),
}
DAMAGED_RE = re.compile(r"\bбит(ый|ая|ое)\b|не\s+на\s+ходу|после\s+дтп|требует\s+(ремонта|вложений)|на\s+запчаст|"
                        r"утоплен|после\s+пожара|под\s+восстановлени|не\s+заводится", re.I)
# Отрицания, которые частники пишут постоянно: «не битая», «вложений не требует», «без ДТП»
NOT_DAMAGED_RE = re.compile(r"\bне\s+бит(ый|ая|ое)\b|\bне\s+требует\s+(ремонта|вложений)|\bвложений\s+не\s+требует|"
                            r"\bбез\s+дтп\b|\bне\s+был\w*\s+(в\s+дтп|после\s+дтп)", re.I)


def is_damaged(text: str) -> bool:
    return bool(DAMAGED_RE.search(NOT_DAMAGED_RE.sub(" ", text)))
_YEAR_RE = re.compile(r"(?:,\s*|\b)((?:19[89]|20[0-3])\d)\b")
_KM_RE = re.compile(r"(\d[\d\s ]*(?:[.,]\d)?)\s*(тыс\.?)?\s*км\b", re.I)


@dataclass
class CarFacts:
    year: int | None = None
    mileage: int | None = None   # км
    gearbox: str = ""
    fuel: str = ""
    drive: str = ""
    damaged: bool = False
    is_new: bool = False


def _match(table: dict, text: str) -> str:
    for key, (_, rx) in table.items():
        if rx.search(text):
            return key
    return ""


def car_facts(l: Listing) -> CarFacts:
    head = f"{l.title} {l.specs}"
    text = f"{head} {' '.join(f'{k} {v}' for k, v in l.params.items())}"
    f = CarFacts()
    year_param = next((v for k, v in l.params.items() if k.lower().startswith("год")), "")
    m = _YEAR_RE.search(year_param or l.title) or _YEAR_RE.search(l.specs)
    if m:
        f.year = int(m.group(1))
    mileage_param = next((v for k, v in l.params.items() if k.lower().startswith("пробег")), "")
    km_text = mileage_param + (" км" if mileage_param and "км" not in mileage_param else "") if mileage_param else head
    m = _KM_RE.search(km_text)
    if m:
        num = float(re.sub(r"[\s ]", "", m.group(1)).replace(",", "."))
        f.mileage = int(num * 1000) if m.group(2) else int(num)
    f.gearbox = _match(GEARBOX, text)
    f.fuel = _match(FUEL, text)
    f.drive = _match(DRIVE, text)
    f.damaged = is_damaged(f"{text} {l.description}")
    f.is_new = bool(re.search(r"\bнов(ый|ая|ое)\b|без пробега", text, re.I))
    return f


def facts_line(f: CarFacts) -> str:
    parts = []
    if f.year:
        parts.append(f"{f.year} г.")
    if f.mileage is not None:
        parts.append(f"{f.mileage:,} км".replace(",", " "))
    for table, key in ((GEARBOX, f.gearbox), (FUEL, f.fuel), (DRIVE, f.drive)):
        if key:
            parts.append(table[key][0].lower())
    return ", ".join(parts)


def passes_car_filters(l: Listing, flt: dict) -> tuple[bool, str]:
    """flt: year_min, year_max, mileage_max, gearbox[], fuel[], drive[], no_damaged."""
    if not flt:
        return True, ""
    f = car_facts(l)
    if flt.get("year_min") and f.year and f.year < flt["year_min"]:
        return False, "год выпуска"
    if flt.get("year_max") and f.year and f.year > flt["year_max"]:
        return False, "год выпуска"
    if flt.get("mileage_max") and f.mileage is not None and f.mileage > flt["mileage_max"]:
        return False, "пробег"
    for key, table_key, value in (("gearbox", "коробка", f.gearbox), ("fuel", "топливо", f.fuel), ("drive", "привод", f.drive)):
        allowed = flt.get(key) or []
        if allowed and value and value not in allowed:
            return False, table_key
    if flt.get("no_damaged") and f.damaged:
        return False, "битый/не на ходу"
    return True, ""
