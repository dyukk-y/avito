"""Популярные модели: кнопки в мастере и понимание русских названий («камри», «солярис»).

Слаг — часть адреса на Дроме. Если он вдруг не подойдёт (404), мастер сам переключится на поиск по марке
и фильтр по названию — поэтому ошибка в таблице не ломает отслеживание.
"""
from __future__ import annotations

import re

from ..analysis.lang import phonetic

# марка -> [(название, слаг, русские и разговорные названия)]
MODELS: dict[str, list[tuple[str, str, str]]] = {
    "lada": [("Granta", "granta", "гранта"), ("Vesta", "vesta", "веста"), ("Priora", "priora", "приора"),
             ("Kalina", "kalina", "калина"), ("Largus", "largus", "ларгус"), ("XRAY", "xray", "иксрей|х-рей|xray"),
             ("Niva Travel", "niva_travel", "нива тревел"), ("Niva Legend", "niva_legend", "нива легенд"),
             ("Niva", "niva", "нива"), ("2107", "2107", "семерка"), ("2114", "2114", "четырка")],
    "toyota": [("Camry", "camry", "камри"), ("Corolla", "corolla", "королла|корола"), ("RAV4", "rav4", "рав4|рав 4|rav 4"),
               ("Land Cruiser Prado", "land_cruiser_prado", "прадо|ленд крузер прадо|prado"),
               ("Land Cruiser", "land_cruiser", "ленд крузер|крузак|лэнд крузер"), ("Highlander", "highlander", "хайлендер"),
               ("Hilux", "hilux", "хайлюкс"), ("Prius", "prius", "приус"), ("Mark II", "mark_ii", "марк 2|марк2|mark 2"),
               ("Vitz", "vitz", "витц"), ("Yaris", "yaris", "ярис"), ("Harrier", "harrier", "харриер"),
               ("Alphard", "alphard", "альфард"), ("Aqua", "aqua", "")],
    "kia": [("Rio", "rio", "рио"), ("Sportage", "sportage", "спортейдж|спортаж"), ("Ceed", "ceed", "сид"),
            ("Cerato", "cerato", "серато|церато"), ("Sorento", "sorento", "соренто"), ("Optima", "optima", "оптима"),
            ("K5", "k5", "к5"), ("Soul", "soul", ""), ("Picanto", "picanto", "пиканто"), ("Seltos", "seltos", "селтос"),
            ("Mohave", "mohave", "мохаве")],
    "hyundai": [("Solaris", "solaris", "солярис"), ("Creta", "creta", "крета"), ("Tucson", "tucson", "туссан|туксон"),
                ("Santa Fe", "santa_fe", "санта фе|сантафе"), ("Elantra", "elantra", "элантра"),
                ("Sonata", "sonata", "соната"), ("Accent", "accent", "акцент"), ("ix35", "ix35", "ай икс 35"),
                ("Getz", "getz", "гетц"), ("i30", "i30", ""), ("i40", "i40", "")],
    "volkswagen": [("Polo", "polo", ""), ("Tiguan", "tiguan", "тигуан"), ("Passat", "passat", "пассат"),
                   ("Golf", "golf", ""), ("Jetta", "jetta", "джетта"), ("Touareg", "touareg", "туарег"),
                   ("Transporter", "transporter", "транспортер"), ("Multivan", "multivan", "мультивен")],
    "skoda": [("Octavia", "octavia", "октавия"), ("Rapid", "rapid", "рапид"), ("Kodiaq", "kodiaq", "кодиак"),
              ("Karoq", "karoq", "карок"), ("Superb", "superb", "суперб"), ("Fabia", "fabia", "фабия"), ("Yeti", "yeti", "йети")],
    "renault": [("Logan", "logan", "логан"), ("Duster", "duster", "дастер"), ("Sandero", "sandero", "сандеро"),
                ("Kaptur", "kaptur", "каптюр|каптур"), ("Arkana", "arkana", "аркана"), ("Megane", "megane", "меган"),
                ("Fluence", "fluence", "флюенс")],
    "nissan": [("Qashqai", "qashqai", "кашкай"), ("X-Trail", "x-trail", "икстрейл|х-трейл|икс трейл|xtrail|x trail"),
               ("Almera", "almera", "альмера"), ("Teana", "teana", "теана"), ("Juke", "juke", "жук|джук"),
               ("Note", "note", ""), ("Tiida", "tiida", "тиида"), ("Murano", "murano", "мурано"), ("Patrol", "patrol", "")],
    "mitsubishi": [("Outlander", "outlander", "аутлендер|аутлэндер"), ("Lancer", "lancer", "лансер"),
                   ("Pajero Sport", "pajero_sport", "паджеро спорт"), ("Pajero", "pajero", "паджеро"), ("ASX", "asx", "асх"),
                   ("L200", "l200", "л200"), ("Delica", "delica", "делика")],
    "mazda": [("Mazda3", "mazda3", "мазда 3|mazda 3|мазда3"), ("Mazda6", "mazda6", "мазда 6|mazda 6|мазда6"),
              ("CX-5", "cx-5", "cx5|сх5|сх-5|cx 5"), ("CX-7", "cx-7", "cx7|сх7|сх-7"), ("CX-9", "cx-9", "cx9|сх9|сх-9"),
              ("Demio", "demio", "демио")],
    "honda": [("CR-V", "cr-v", "срв|црв|cr v|crv"), ("Civic", "civic", "цивик|сивик"), ("Accord", "accord", "аккорд"),
              ("Fit", "fit", ""), ("Vezel", "vezel", "везел"), ("Freed", "freed", "фрид"), ("Stepwgn", "stepwgn", "степвагон")],
    "ford": [("Focus", "focus", "фокус"), ("Mondeo", "mondeo", "мондео"), ("Kuga", "kuga", "куга"),
             ("Fiesta", "fiesta", "фиеста"), ("Explorer", "explorer", "эксплорер"), ("EcoSport", "ecosport", "экоспорт")],
    "chevrolet": [("Cruze", "cruze", "круз"), ("Lacetti", "lacetti", "лачетти"), ("Aveo", "aveo", "авео"),
                  ("Captiva", "captiva", "каптива"), ("Cobalt", "cobalt", "кобальт"), ("Orlando", "orlando", "орландо"),
                  ("Tahoe", "tahoe", "тахо")],
    "bmw": [("X5", "x5", "х5"), ("X3", "x3", "х3"), ("X6", "x6", "х6"), ("X1", "x1", "х1"),
            ("3-Series", "3-series", "3 серии|3 серия|тройка"), ("5-Series", "5-series", "5 серии|5 серия|пятерка"),
            ("7-Series", "7-series", "7 серии|7 серия|семерка")],
    "mercedes-benz": [("E-Class", "e-class", "е класс|e класс|ешка"), ("C-Class", "c-class", "с класс|c класс|цешка"),
                      ("S-Class", "s-class", "s класс|эска"), ("GLE", "gle", "гле"), ("GLC", "glc", "глц"),
                      ("G-Class", "g-class", "гелик|гелендваген|g класс"), ("M-Class", "m-class", "ml")],
    "audi": [("A4", "a4", "а4"), ("A6", "a6", "а6"), ("A3", "a3", "а3"), ("A5", "a5", "а5"), ("Q5", "q5", "ку5"),
             ("Q7", "q7", "ку7"), ("Q3", "q3", "ку3")],
    "lexus": [("RX350", "rx350", "рх350|rx 350"), ("RX300", "rx300", "рх300|rx 300"), ("LX570", "lx570", "лх570|lx 570"),
              ("NX200", "nx200", "nx 200"), ("GX460", "gx460", "gx 460"), ("ES250", "es250", "es 250"), ("IS250", "is250", "is 250")],
    "subaru": [("Forester", "forester", "форестер"), ("Impreza", "impreza", "импреза"), ("Outback", "outback", "аутбек"),
               ("Legacy", "legacy", "легаси"), ("XV", "xv", "")],
    "haval": [("Jolion", "jolion", "джолион"), ("F7", "f7", "ф7"), ("Dargo", "dargo", "дарго"), ("F7x", "f7x", "ф7х"),
              ("H6", "h6", ""), ("M6", "m6", "")],
    "chery": [("Tiggo 7 Pro", "tiggo_7_pro", "тигго 7 про"), ("Tiggo 7 Pro Max", "tiggo_7_pro_max", "тигго 7 про макс"),
              ("Tiggo 4", "tiggo_4", "тигго 4"), ("Tiggo 8", "tiggo_8", "тигго 8"), ("Arrizo 8", "arrizo_8", "арризо 8")],
    "geely": [("Coolray", "coolray", "кулрей"), ("Monjaro", "monjaro", "монжаро"), ("Atlas Pro", "atlas_pro", "атлас про"),
              ("Atlas", "atlas", ""), ("Tugella", "tugella", "тугелла"), ("Emgrand", "emgrand", "эмгранд")],
    "changan": [("CS35 Plus", "cs35_plus", "cs35"), ("CS55 Plus", "cs55_plus", "cs55"), ("CS75", "cs75", ""),
                ("UNI-K", "uni-k", "юни к|uni k"), ("UNI-V", "uni-v", "юни в|uni v"), ("UNI-T", "uni-t", "uni t")],
    "exeed": [("TXL", "txl", ""), ("LX", "lx", ""), ("VX", "vx", ""), ("RX", "rx", "")],
    "omoda": [("C5", "c5", "с5"), ("S5", "s5", "")],
    "volvo": [("XC60", "xc60", "хс60|xc 60"), ("XC90", "xc90", "хс90|xc 90"), ("S60", "s60", ""), ("V60", "v60", "")],
    "land_rover": [("Range Rover Sport", "range_rover_sport", "рендж ровер спорт"), ("Range Rover", "range_rover", "рендж ровер"),
                   ("Range Rover Evoque", "range_rover_evoque", "эвок|evoque"), ("Discovery", "discovery", "дискавери"),
                   ("Freelander", "freelander", "фрилендер"), ("Defender", "defender", "дефендер")],
    "porsche": [("Cayenne", "cayenne", "каен|кайен"), ("Macan", "macan", "макан"), ("Panamera", "panamera", "панамера")],
    "opel": [("Astra", "astra", "астра"), ("Corsa", "corsa", "корса"), ("Insignia", "insignia", "инсигния"),
             ("Zafira", "zafira", "зафира"), ("Mokka", "mokka", "мокка")],
    "peugeot": [("308", "308", ""), ("408", "408", ""), ("3008", "3008", ""), ("206", "206", ""), ("307", "307", "")],
    "suzuki": [("Grand Vitara", "grand_vitara", "гранд витара"), ("Vitara", "vitara", "витара"), ("SX4", "sx4", ""),
               ("Jimny", "jimny", "джимни"), ("Swift", "swift", "свифт")],
    "uaz": [("Патриот", "patriot", "patriot"), ("Буханка", "buhanka", "буханку"), ("Хантер", "hunter", "hunter"),
            ("Пикап", "pickup", "pickup")],
    "jeep": [("Grand Cherokee", "grand_cherokee", "гранд чероки|гранд черокки"), ("Cherokee", "cherokee", "чероки|черокки"),
             ("Wrangler", "wrangler", "вранглер"), ("Compass", "compass", "")],
    "gaz": [("ГАЗель", "gazel", "газель"), ("Соболь", "sobol", ""), ("31105 Волга", "31105_volga", "волга")],
}
# Слова, которые значат не только машину: без марки рядом не считаем их моделью («жук», «атлас», «калина»)
_AMBIGUOUS = {"жук", "акцент", "сид", "тройка", "пятерка", "семерка", "четырка", "фокус", "fit", "note", "soul", "golf", "polo",
              "patrol", "atlas", "rapid", "accent", "focus", "legacy", "accord", "аккорд", "rio", "рио", "optima", "оптима",
              "соната", "sonata", "пикап", "соболь", "astra", "астра", "корса", "калина", "lx", "vx", "rx", "c5", "с5", "s5", "h6",
              "m6", "f7", "ф7", "f7x", "308", "408", "3008", "206", "307", "2107", "2114", "ml", "a3", "a4", "a5", "a6", "а3",
              "а4", "а5", "а6", "x1", "x3", "x5", "x6", "х1", "х3", "х5", "х6", "k5", "к5", "i30", "i40", "s60", "v60", "xv",
              "sx4", "discovery", "defender", "explorer", "swift", "aqua", "нива", "меган", "transporter", "транспортер",
              "cs75", "веста", "гранта", "freed", "фрид", "эска", "круз", "corsa", "dargo", "hunter",
              "хантер", "patriot", "патриот", "cobalt", "кобальт", "harrier", "харриер", "фиеста", "fiesta",
              "compass"}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s-]", " ", text.lower().replace("ё", "е")).split())


def _aliases(name: str, slug: str, extra: str) -> list[str]:
    out = [_norm(name), slug.replace("_", " "), *[_norm(x) for x in extra.split("|") if x]]
    return sorted(set(out), key=len, reverse=True)


_TABLE: list[tuple[str, str, str, str]] = sorted(
    ((alias, brand, slug, name) for brand, models in MODELS.items() for name, slug, extra in models
     for alias in _aliases(name, slug, extra)), key=lambda x: -len(x[0]))


_BMW = re.compile(r"(?<![\w-])([1-8])\s?[1-6]\d\s?(?:xd|xi|ld|li|is|d|i|e)?(?![\w-])")
_MERC = re.compile(r"(?<![\w-])(gl[abcesk]?|cl[as]|ml|[abcegsабсегв])[\s-]?[1-6]\d{2}(?:d|e|amg)?(?![\w-])")
_MERC_CLASS = {"а": "a", "б": "b", "в": "b", "с": "c", "е": "e", "г": "g", "ml": "m"}
# Кузова, которыми называют машину вместо модели: «бмв е39», «мерседес w211»
_CHASSIS: dict[str, dict[str, tuple[str, str]]] = {
    "bmw": {code: model for codes, model in (
        ("e30 e36 e46 e90 e91 e92 e93 f30 f31 g20", ("3-series", "3-Series")), ("e34 e39 e60 e61 f10 f11 g30", ("5-series", "5-Series")),
        ("e38 e65 e66 f01 f02 g11 g12", ("7-series", "7-Series")), ("e53 e70 f15 g05", ("x5", "X5")), ("e83 f25 g01", ("x3", "X3")),
    ) for code in codes.split()},
    "mercedes-benz": {code: model for codes, model in (
        ("w202 w203 w204 w205", ("c-class", "C-Class")), ("w124 w210 w211 w212 w213", ("e-class", "E-Class")),
        ("w140 w220 w221 w222 w223", ("s-class", "S-Class")), ("w163 w164 w166", ("m-class", "M-Class")), ("w463", ("g-class", "G-Class")),
    ) for code in codes.split()},
}


def _by_index(text: str, brand: str) -> tuple[str, str, str, str] | None:
    """«bmw 520» и «бмв е39» — это 5-Series, «мерседес е200» — E-Class: на Дроме модель называется классом.
    Последнее поле пустое: сам индекс в поиск не попал, и мастер честно покажет его в «не учёл»."""
    t = _norm(text)
    for word in t.translate(str.maketrans("ефгв", "efgw")).split():
        if word in _CHASSIS.get(brand, {}):
            return brand, *_CHASSIS[brand][word], ""
    if brand == "bmw" and (m := _BMW.search(t)):
        return brand, f"{m.group(1)}-series", f"{m.group(1)}-Series", ""
    if brand == "mercedes-benz" and (m := _MERC.search(t)):
        cls = _MERC_CLASS.get(m.group(1), m.group(1))
        known = {name.lower(): slug for name, slug, _ in MODELS[brand]}
        if cls in known:                                                        # GLE, GLC
            return brand, known[cls], cls.upper(), ""
        return brand, f"{cls}-class", f"{cls.upper()}-Class" if len(cls) == 1 else cls.upper(), ""
    return None


def find_model(text: str, brand: str = "") -> tuple[str, str, str, str] | None:
    """(марка, слаг, название, как написано в тексте) — самое длинное совпадение. Без марки — только однозначные слова."""
    t = re.sub(r"(?<=[\w])-(?=класс|сери)", " ", f" {_norm(text)} ")          # «E-класс» = «E класс»
    for alias, b, slug, name in _TABLE:
        if brand and b != brand:
            continue
        if not brand and alias in _AMBIGUOUS:
            continue
        if f" {alias} " in t:
            return b, slug, name, alias
    if found := _by_index(text, brand):
        return found
    if brand:           # опечатки и другое написание: «кемри», «хайландер»
        for word in _norm(text).split():
            ph = phonetic(word)
            for alias, b, slug, name in _TABLE:
                if b == brand and len(ph) >= 4 and " " not in alias and phonetic(alias) == ph:
                    return b, slug, name, word
    return None


def bare_model(word: str) -> tuple[str, str, str, str] | None:
    """Модель без марки по слову, у которого есть и другие значения: «нива», «веста». Решает тот, кто видит всю фразу."""
    forms = {word, word[:-1] + "а"} if word.endswith("у") else {word}
    return next(((b, slug, name, word) for alias, b, slug, name in _TABLE
                 if alias in forms and alias in _AMBIGUOUS and alias != "пикап"), None)


def popular(brand: str, n: int = 12) -> list[tuple[str, str]]:
    return [(name, slug) for name, slug, _ in MODELS.get(brand, [])[:n]]
