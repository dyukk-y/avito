"""Ссылки Дрома (auto.drom.ru): построение выдачи, распознавание объявлений."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ..avito.urls import MORE_CITIES
from ..money import short_money

DROM_HOST_RE = re.compile(r"(^|\.)drom\.ru$", re.I)
_ITEM_RE = re.compile(r"/(\d{6,12})\.html?$")
_URL_IN_TEXT_RE = re.compile(r"https?://(?:[\w-]+\.)?drom\.ru/[^\s<>\"']*", re.I)

# Популярные марки: название на кнопке -> часть адреса на Дроме
BRANDS: list[tuple[str, str]] = [
    ("Lada (ВАЗ)", "lada"), ("Toyota", "toyota"), ("Kia", "kia"), ("Hyundai", "hyundai"),
    ("Volkswagen", "volkswagen"), ("Skoda", "skoda"), ("Renault", "renault"), ("Nissan", "nissan"),
    ("Mitsubishi", "mitsubishi"), ("Mazda", "mazda"), ("Honda", "honda"), ("Ford", "ford"),
    ("Chevrolet", "chevrolet"), ("BMW", "bmw"), ("Mercedes-Benz", "mercedes-benz"), ("Audi", "audi"),
    ("Lexus", "lexus"), ("Subaru", "subaru"), ("Haval", "haval"), ("Chery", "chery"), ("Geely", "geely"),
    ("Changan", "changan"), ("Exeed", "exeed"), ("Omoda", "omoda"), ("Volvo", "volvo"), ("Land Rover", "land_rover"),
    ("Porsche", "porsche"), ("Opel", "opel"), ("Peugeot", "peugeot"), ("Suzuki", "suzuki"), ("УАЗ", "uaz"),
    ("ГАЗ", "gaz"),
]
# Остальные марки: на кнопках не показываем, но текстом понимаем
MORE_BRANDS: list[tuple[str, str]] = [
    ("Tesla", "tesla"), ("Infiniti", "infiniti"), ("Daewoo", "daewoo"), ("Citroen", "citroen"), ("Daihatsu", "daihatsu"),
    ("Isuzu", "isuzu"), ("SsangYong", "ssang_yong"), ("Great Wall", "great_wall"), ("BYD", "byd"), ("Jetour", "jetour"),
    ("Jaecoo", "jaecoo"), ("Zeekr", "zeekr"), ("Fiat", "fiat"), ("Jeep", "jeep"), ("Cadillac", "cadillac"), ("Lifan", "lifan"),
]
BRAND_BY_SLUG = {slug: name for name, slug in [*BRANDS, *MORE_BRANDS]}

# Регионы Дрома: город на кнопке -> код региона в адресе (auto.drom.ru/regionNN/...)
REGIONS: list[tuple[str, int]] = [
    ("Москва", 77), ("Санкт-Петербург", 78), ("Московская обл.", 50), ("Ленинградская обл.", 47),
    ("Новосибирск", 54), ("Екатеринбург", 66), ("Казань", 16), ("Нижний Новгород", 52), ("Краснодар", 23),
    ("Самара", 63), ("Уфа", 2), ("Челябинск", 74), ("Омск", 55), ("Ростов-на-Дону", 61), ("Пермь", 59),
    ("Воронеж", 36), ("Волгоград", 34), ("Красноярск", 24), ("Владивосток", 25), ("Иркутск", 38),
    ("Хабаровск", 27), ("Тюмень", 72), ("Барнаул", 22), ("Томск", 70), ("Кемерово", 42), ("Саратов", 64),
    ("Ярославль", 76), ("Тула", 71), ("Рязань", 62), ("Оренбург", 56), ("Ижевск", 18), ("Пенза", 58),
    ("Липецк", 48), ("Калининград", 39), ("Ставрополь", 26), ("Белгород", 31), ("Улан-Удэ", 3),
    ("Якутск", 14), ("Чита", 75), ("Благовещенск", 28), ("Южно-Сахалинск", 65),
]
# Остальные города: на кнопках не показываем, но текстом понимаем (код региона Дрома = код субъекта РФ)
MORE_REGIONS: dict[str, int] = {
    "Тверь": 69, "Брянск": 32, "Курск": 46, "Смоленск": 67, "Калуга": 40, "Орёл": 57, "Владимир": 33, "Иваново": 37,
    "Кострома": 44, "Вологда": 35, "Череповец": 35, "Архангельск": 29, "Мурманск": 51, "Петрозаводск": 10, "Псков": 60,
    "Великий Новгород": 53, "Чебоксары": 21, "Саранск": 13, "Йошкар-Ола": 12, "Киров": 43, "Ульяновск": 73,
    "Астрахань": 30, "Тамбов": 68, "Сыктывкар": 11, "Сургут": 86, "Нижневартовск": 86, "Курган": 45,
    "Магнитогорск": 74, "Нижний Тагил": 66, "Набережные Челны": 16, "Стерлитамак": 2, "Новокузнецк": 42,
    "Абакан": 19, "Братск": 38, "Ангарск": 38, "Новороссийск": 23, "Сочи": 23, "Таганрог": 61, "Волжский": 34,
    "Тольятти": 63, "Махачкала": 5, "Симферополь": 82, "Севастополь": 92,
}
MORE_REGIONS |= {name: code for code, names in MORE_CITIES.items() for name in names.split(", ")}
REGION_BY_CODE = {**{code: name for name, code in reversed(MORE_REGIONS.items())}, **{code: name for name, code in REGIONS}}

_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                      "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"], strict=True))


def slugify(text: str) -> str:
    """«Land Cruiser Prado» → «land_cruiser_prado», «Веста» → «vesta»."""
    t = "".join(_TRANSLIT.get(ch, ch) for ch in text.strip().lower())
    t = re.sub(r"[\s/]+", "_", t)
    t = re.sub(r"[^a-z0-9_\-]", "", t)
    return t.strip("_-")


# Русские и разговорные названия марок
BRAND_ALIASES: dict[str, str] = {
    "ваз": "lada", "лада": "lada", "тойота": "toyota", "киа": "kia", "кия": "kia", "хендай": "hyundai",
    "хундай": "hyundai", "хёндэ": "hyundai", "фольксваген": "volkswagen", "шкода": "skoda", "рено": "renault",
    "ниссан": "nissan", "митсубиси": "mitsubishi", "мицубиси": "mitsubishi", "мазда": "mazda", "хонда": "honda",
    "форд": "ford", "шевроле": "chevrolet", "бмв": "bmw", "мерседес": "mercedes-benz", "mercedes": "mercedes-benz",
    "ауди": "audi", "лексус": "lexus", "субару": "subaru", "хавал": "haval", "хавейл": "haval", "чери": "chery",
    "джили": "geely", "чанган": "changan", "вольво": "volvo", "ленд ровер": "land_rover", "порше": "porsche",
    "опель": "opel", "пежо": "peugeot", "сузуки": "suzuki", "уаз": "uaz", "газ": "gaz", "land rover": "land_rover",
    "range rover": "land_rover", "lada": "lada", "жигули": "lada", "фольц": "volkswagen", "мерс": "mercedes-benz",
    "мерин": "mercedes-benz", "бэха": "bmw", "тойоту": "toyota", "тойоты": "toyota", "шкоду": "skoda", "ладу": "lada",
    "мазду": "mazda", "хонду": "honda", "хёндай": "hyundai", "хендэ": "hyundai", "хендэй": "hyundai",
    "хундэй": "hyundai", "эксид": "exeed", "омода": "omoda", "черри": "chery", "джилли": "geely",
    "лэнд ровер": "land_rover", "рендж ровер": "land_rover", "vw": "volkswagen",
    "тесла": "tesla", "теслу": "tesla", "инфинити": "infiniti", "дэу": "daewoo", "деу": "daewoo", "ситроен": "citroen",
    "дайхатсу": "daihatsu", "исузу": "isuzu", "ссангйонг": "ssang_yong", "санг йонг": "ssang_yong", "ssangyong": "ssang_yong",
    "грейт вол": "great_wall", "бид": "byd", "джетур": "jetour", "джейку": "jaecoo", "зикр": "zeekr", "фиат": "fiat",
    "кадиллак": "cadillac", "лифан": "lifan",
}


def find_brand(text: str) -> str:
    """Слаг марки по тому, что ввёл пользователь («тойота», «Toyota», «ВАЗ»)."""
    t = " ".join(text.lower().split())
    if t in BRAND_ALIASES:
        return BRAND_ALIASES[t]
    for name, slug in [*BRANDS, *MORE_BRANDS]:
        if t == name.lower() or t == slug:
            return slug
    return slugify(text)


def build_search_url(brand: str = "", model: str = "", region: int | None = None, price_min: int | None = None,
                     price_max: int | None = None, year_min: int | None = None, year_max: int | None = None) -> str:
    parts = []
    if region:
        parts.append(f"region{region}")
    if brand:
        parts.append(brand)
        if model:
            parts.append(model)
    if not brand:
        parts.append("all")
    path = "/" + "/".join(parts) + "/"
    params = []
    if price_min:
        params.append(("minprice", str(price_min)))
    if price_max:
        params.append(("maxprice", str(price_max)))
    if year_min:
        params.append(("minyear", str(year_min)))
    if year_max:
        params.append(("maxyear", str(year_max)))
    return urlunparse(("https", "auto.drom.ru", path, "", urlencode(params), ""))


def is_drom_url(url: str) -> bool:
    try:
        p = urlparse(url.strip())
    except ValueError:
        return False
    return p.scheme in {"http", "https"} and bool(DROM_HOST_RE.search(p.hostname or ""))


def find_drom_url(text: str | None) -> str | None:
    if not text:
        return None
    m = _URL_IN_TEXT_RE.search(text)
    return m.group(0).rstrip(").,;!") if m else None


def extract_item_id(url: str) -> str | None:
    """ID объявления Дрома с префиксом «d» (чтобы не пересекаться с ID Авито)."""
    try:
        path = urlparse(url.strip()).path
    except ValueError:
        return None
    m = _ITEM_RE.search(path)
    return f"d{m.group(1)}" if m else None


def is_item_url(url: str) -> bool:
    return is_drom_url(url) and extract_item_id(url) is not None


def is_search_url(url: str) -> bool:
    if not is_drom_url(url) or is_item_url(url):
        return False
    p = urlparse(url.strip())
    host = (p.hostname or "").lower()
    # auto.drom.ru/… и городские поддомены (moscow.drom.ru/auto/…) — это выдача автомобилей
    return host == "auto.drom.ru" or "/auto" in p.path or host.count(".") == 2 and host != "www.drom.ru"


def normalize_search_url(url: str) -> str:
    p = urlparse(url.strip())
    params = [(k, v) for k, v in parse_qsl(p.query) if not k.startswith("utm_") and k not in {"page", "from"}]
    path = re.sub(r"/page\d+/?", "/", p.path)
    if not path.endswith("/"):
        path += "/"
    return urlunparse(("https", (p.hostname or "auto.drom.ru").lower(), path, "", urlencode(params), ""))


def normalize_item_url(url: str) -> str:
    p = urlparse(url.strip())
    return urlunparse(("https", (p.hostname or "auto.drom.ru").lower(), p.path, "", "", ""))


def suggest_name(url: str) -> str:
    p = urlparse(url)
    segments = [s for s in p.path.split("/") if s and s != "all" and s != "auto"]
    parts = []
    region = next((s for s in segments if re.fullmatch(r"region\d+", s)), None)
    rest = [s for s in segments if s != region]
    if rest:
        brand = BRAND_BY_SLUG.get(rest[0], rest[0].replace("_", " ").title())
        parts.append(brand + (" " + rest[1].replace("_", " ").title() if len(rest) > 1 else ""))
    else:
        parts.append("Все авто")
    q = dict(parse_qsl(p.query))
    if q.get("maxprice", "").isdigit():
        parts.append(f"до {short_money(int(q['maxprice']))}")
    if region:
        parts.append(REGION_BY_CODE.get(int(region[6:]), region))
    elif (p.hostname or "").split(".")[0] not in {"auto", "www", "drom"}:
        parts.append((p.hostname or "").split(".")[0].capitalize())
    return " · ".join(parts)[:60]
