"""Работа со ссылками Авито: нормализация, тип ссылки, категория, ID объявления."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

AVITO_HOSTS = {"avito.ru", "www.avito.ru", "m.avito.ru"}
# Параметры, которые не влияют на выдачу (метки, контекст приложения)
JUNK_PARAMS = {"context", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
               "from", "slocation", "localPriority", "iid", "src", "referrer", "searchId"}
SORT_BY_DATE = "104"

_ITEM_ID_RE = re.compile(r"_(\d{7,12})(?:$|[/?#])")
_SHORT_ITEM_RE = re.compile(r"^/(\d{7,12})/?$")
_URL_IN_TEXT_RE = re.compile(r"https?://(?:www\.|m\.)?avito\.ru/[^\s<>\"']+", re.I)


def find_avito_url(text: str | None) -> str | None:
    """Находит первую ссылку на Авито в произвольном тексте (например, пересланном сообщении)."""
    if not text:
        return None
    m = _URL_IN_TEXT_RE.search(text)
    return m.group(0).rstrip(").,;!") if m else None


def is_avito_url(url: str) -> bool:
    try:
        p = urlparse(url.strip())
    except ValueError:
        return False
    return p.scheme in {"http", "https"} and (p.hostname or "").lower() in AVITO_HOSTS


def extract_item_id(url: str) -> str | None:
    """ID объявления из ссылки на объявление; None — если это не объявление."""
    try:
        p = urlparse(url.strip())
    except ValueError:
        return None
    path = p.path.rstrip("/")
    m = _SHORT_ITEM_RE.match(path + "/") or _SHORT_ITEM_RE.match(path)
    if m:
        return m.group(1)
    m = _ITEM_ID_RE.search(path + "/")
    return m.group(1) if m else None


def is_item_url(url: str) -> bool:
    return is_avito_url(url) and extract_item_id(url) is not None


def is_search_url(url: str) -> bool:
    if not is_avito_url(url) or is_item_url(url):
        return False
    p = urlparse(url.strip())
    segments = [s for s in p.path.split("/") if s]
    # Выдача — это минимум город (/moskva) или город+категория, либо поиск ?q=
    blocked = {"profile", "user", "brands", "favorites", "account", "items", "support", "help"}
    if segments and segments[0] in blocked:
        return False
    return bool(segments) or "q=" in p.query


def normalize_search_url(raw_url: str) -> str:
    """Чистит ссылку на выдачу и принудительно ставит сортировку «по дате»."""
    p = urlparse(raw_url.strip())
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if k not in JUNK_PARAMS]
    params = [(k, v) for k, v in params if k not in {"s", "p"}]  # p — номер страницы
    params.append(("s", SORT_BY_DATE))
    return urlunparse(("https", "www.avito.ru", p.path.rstrip("/") or "/", "", urlencode(params), ""))


def normalize_item_url(raw_url: str) -> str:
    p = urlparse(raw_url.strip())
    path = p.path
    if path.startswith("http"):
        path = urlparse(path).path
    return urlunparse(("https", "www.avito.ru", path, "", "", ""))


# ---------------------------------------------------------------- категории
# Ключ категории -> подсказки в пути URL и в названии
CATEGORY_HINTS: dict[str, dict[str, tuple[str, ...]]] = {
    "auto": {
        "path": ("avtomobili", "mototsikly_i_mototehnika", "gruzoviki_i_spetstehnika", "vodnyy_transport"),
        "title": ("седан", "хэтчбек", "кроссовер", "универсал", "внедорожник", " л.с", "л.с.", "мкпп", "акпп"),
    },
    "realty": {
        "path": ("kvartiry", "komnaty", "doma_dachi_kottedzhi", "zemelnye_uchastki", "garazhi_i_mashinomesta",
                 "kommercheskaya_nedvizhimost", "nedvizhimost_za_rubezhom"),
        "title": ("-к. квартира", "квартира-студия", "комната", " м²", "сотк"),
    },
    "phones": {
        "path": ("telefony", "mobilnye_telefony", "planshety_i_elektronnye_knigi", "noutbuki", "nastolnye_kompyutery",
                 "tovary_dlya_kompyutera", "audio_i_video", "igry_pristavki_i_programmy", "fototehnika", "orgtehnika_i_rashodniki"),
        "title": ("iphone", "samsung", "xiaomi", "redmi", "galaxy", "pixel", "ipad", "macbook", "ноутбук", "смартфон",
                  "playstation", "ps5", "ps4", "xbox", "airpods", "видеокарт", "rtx", "gtx", "наушник", "телефон"),
    },
    "clothes": {
        "path": ("odezhda_obuv_aksessuary", "detskaya_odezhda_i_obuv", "chasy_i_ukrasheniya", "krasota_i_zdorove"),
        "title": ("кроссовки", "куртка", "пуховик", "платье", "джинсы", "ботинки", "пальто", "размер", "nike", "adidas"),
    },
    "home": {
        "path": ("mebel_i_interer", "bytovaya_tehnika", "remont_i_stroitelstvo", "posuda_i_tovary_dlya_kuhni",
                 "rasteniya", "dlya_doma_i_dachi"),
        "title": ("диван", "шкаф", "кровать", "стол", "холодильник", "стиральн", "посудомоечн", "кресло", "комод"),
    },
    "animals": {
        "path": ("zhivotnye", "sobaki", "koshki", "ptitsy", "akvarium", "drugie_zhivotnye"),
        "title": ("щенок", "щенки", "котенок", "котята", "котёнок"),
    },
    "kids": {
        "path": ("tovary_dlya_detey_i_igrushki",),
        "title": ("коляск", "автокресл", "детск"),
    },
    "sport": {
        "path": ("velosipedy", "sport_i_otdyh", "turizm", "ohota_i_rybalka"),
        "title": ("велосипед", "самокат", "лыжи", "сноуборд", "тренажер", "тренажёр"),
    },
}

CATEGORY_NAMES = {
    "auto": "Транспорт", "realty": "Недвижимость", "phones": "Электроника", "clothes": "Одежда и обувь",
    "home": "Для дома", "animals": "Животные", "kids": "Детские товары", "sport": "Спорт и отдых",
    "general": "Разное",
}


def detect_category(url: str | None = None, title: str | None = None) -> str:
    path = urlparse(url).path.lower() if url else ""
    segments = set(path.split("/"))
    for cat, hints in CATEGORY_HINTS.items():
        if any(h in segments for h in hints["path"]):
            return cat
    t = f" {(title or '').lower()} "
    for cat, hints in CATEGORY_HINTS.items():
        if any(h in t for h in hints["title"]):
            return cat
    return "general"


# Города (транслит Авито) для красивого имени поиска
_CITIES = {
    "moskva": "Москва", "sankt-peterburg": "Санкт-Петербург", "moskovskaya_oblast": "Московская обл.",
    "leningradskaya_oblast": "Ленинградская обл.", "kazan": "Казань", "ekaterinburg": "Екатеринбург",
    "novosibirsk": "Новосибирск", "nizhniy_novgorod": "Нижний Новгород", "krasnodar": "Краснодар",
    "samara": "Самара", "rostov-na-donu": "Ростов-на-Дону", "ufa": "Уфа", "chelyabinsk": "Челябинск",
    "omsk": "Омск", "perm": "Пермь", "voronezh": "Воронеж", "volgograd": "Волгоград", "krasnoyarsk": "Красноярск",
    "tyumen": "Тюмень", "saratov": "Саратов", "tolyatti": "Тольятти", "izhevsk": "Ижевск", "barnaul": "Барнаул",
    "irkutsk": "Иркутск", "habarovsk": "Хабаровск", "vladivostok": "Владивосток", "yaroslavl": "Ярославль",
    "tomsk": "Томск", "orenburg": "Оренбург", "kemerovo": "Кемерово", "ryazan": "Рязань", "penza": "Пенза",
    "lipetsk": "Липецк", "tula": "Тула", "kaliningrad": "Калининград", "sochi": "Сочи", "tver": "Тверь",
    "bryansk": "Брянск", "kursk": "Курск", "belgorod": "Белгород", "smolensk": "Смоленск", "kaluga": "Калуга",
    "orel": "Орёл", "vladimir": "Владимир", "ivanovo": "Иваново", "kostroma": "Кострома", "vologda": "Вологда",
    "cherepovets": "Череповец", "arhangelsk": "Архангельск", "murmansk": "Мурманск", "petrozavodsk": "Петрозаводск",
    "pskov": "Псков", "velikiy_novgorod": "Великий Новгород", "cheboksary": "Чебоксары", "saransk": "Саранск",
    "yoshkar-ola": "Йошкар-Ола", "kirov": "Киров", "ulyanovsk": "Ульяновск", "astrahan": "Астрахань",
    "stavropol": "Ставрополь", "tambov": "Тамбов", "syktyvkar": "Сыктывкар", "surgut": "Сургут",
    "nizhnevartovsk": "Нижневартовск", "kurgan": "Курган", "magnitogorsk": "Магнитогорск",
    "nizhniy_tagil": "Нижний Тагил", "naberezhnye_chelny": "Набережные Челны", "sterlitamak": "Стерлитамак",
    "novokuznetsk": "Новокузнецк", "chita": "Чита", "ulan-ude": "Улан-Удэ", "yakutsk": "Якутск",
    "blagoveschensk": "Благовещенск", "abakan": "Абакан", "bratsk": "Братск", "angarsk": "Ангарск",
    "novorossiysk": "Новороссийск", "taganrog": "Таганрог", "volzhskiy": "Волжский", "mahachkala": "Махачкала",
    "simferopol": "Симферополь", "sevastopol": "Севастополь", "yuzhno-sahalinsk": "Южно-Сахалинск",
    "rossiya": "Вся Россия",
    "all": "Вся Россия",
}


# Города поменьше: код региона (для Дрома) → названия. Адрес на Авито — то же название латиницей
MORE_CITIES: dict[int, str] = {
    50: "Подольск, Химки, Мытищи, Балашиха, Королёв, Люберцы, Одинцово, Красногорск, Щёлково, Домодедово, Серпухов, Коломна, Электросталь, "
        "Раменское, Долгопрудный, Пушкино, Реутов, Жуковский, Ногинск, Орехово-Зуево, Сергиев Посад, Воскресенск, Дмитров, Клин, Чехов, "
        "Истра, Видное, Лобня, Ступино, Наро-Фоминск, Фрязино, Ивантеевка, Дубна, Егорьевск, Солнечногорск",
    47: "Гатчина, Выборг, Всеволожск, Мурино, Кудрово, Сосновый Бор, Тихвин",
    15: "Владикавказ", 95: "Грозный", 7: "Нальчик", 9: "Черкесск", 1: "Майкоп", 8: "Элиста", 49: "Магадан", 41: "Петропавловск-Камчатский",
    23: "Армавир, Анапа, Геленджик, Ейск, Туапсе", 26: "Пятигорск, Кисловодск, Ессентуки, Невинномысск, Минеральные Воды",
    61: "Новочеркасск, Шахты, Волгодонск, Батайск", 63: "Сызрань, Новокуйбышевск", 64: "Балаково, Энгельс", 52: "Дзержинск, Арзамас",
    76: "Рыбинск", 29: "Северодвинск", 31: "Старый Оскол", 40: "Обнинск", 71: "Новомосковск", 33: "Ковров, Муром",
    66: "Каменск-Уральский, Первоуральск", 74: "Златоуст, Миасс, Копейск", 56: "Орск", 2: "Нефтекамск, Салават, Октябрьский",
    16: "Нижнекамск, Альметьевск", 59: "Березники", 22: "Бийск, Рубцовск", 42: "Прокопьевск", 24: "Норильск, Ачинск",
    25: "Находка, Уссурийск, Артём", 27: "Комсомольск-на-Амуре", 86: "Ханты-Мансийск, Нефтеюганск", 89: "Новый Уренгой, Ноябрьск",
    72: "Тобольск", 82: "Ялта, Керчь, Евпатория, Феодосия",
}


def suggest_search_name(url: str) -> str:
    p = urlparse(url)
    q = dict(parse_qsl(p.query))
    segments = [s for s in p.path.split("/") if s]
    parts: list[str] = []
    if q.get("q"):
        parts.append(q["q"][:40])
    elif len(segments) > 1:
        last = segments[-1]
        if "-ASg" in last or last.startswith("ASg"):  # закодированные фильтры
            last = segments[-2] if len(segments) > 2 else last.split("-ASg")[0]
        last = re.sub(r"-ASg.*$", "", last)
        if last:
            parts.append(last.replace("_", " ").replace("-", " ").capitalize())
    else:
        parts.append(CATEGORY_NAMES[detect_category(url)])
    if segments:
        city = _CITIES.get(segments[0])
        if city:
            parts.append(city)
    name = " · ".join(parts) or "Поиск"
    return name[:60]


# ---------------------------------------------------------------- конструктор выдачи

# Категории для мастера: (название на кнопке, часть адреса)
CATEGORIES: list[tuple[str, str]] = [
    ("🌐 Все категории", ""), ("📱 Телефоны", "telefony"), ("💻 Ноутбуки", "noutbuki"),
    ("📲 Планшеты", "planshety_i_elektronnye_knigi"), ("🖥 Комплектующие ПК", "tovary_dlya_kompyutera"),
    ("🎮 Игры и приставки", "igry_pristavki_i_programmy"), ("🎧 Аудио и видео", "audio_i_video"),
    ("📷 Фототехника", "fototehnika"), ("🚗 Автомобили", "avtomobili"), ("🏍 Мототехника", "mototsikly_i_mototehnika"),
    ("🔧 Запчасти", "zapchasti_i_aksessuary"), ("🏢 Квартиры", "kvartiry"), ("🏡 Дома и дачи", "doma_dachi_kottedzhi"),
    ("👕 Одежда и обувь", "odezhda_obuv_aksessuary"), ("🧸 Детские товары", "tovary_dlya_detey_i_igrushki"),
    ("🛋 Мебель", "mebel_i_interer"), ("🧺 Бытовая техника", "bytovaya_tehnika"),
    ("🛠 Ремонт и стройка", "remont_i_stroitelstvo"), ("🚲 Велосипеды", "velosipedy"), ("⚽ Спорт и отдых", "sport_i_otdyh"),
    ("🐶 Собаки", "sobaki"), ("🐱 Кошки", "koshki"), ("⌚ Часы и украшения", "chasy_i_ukrasheniya"),
]
CATEGORY_TITLE = {slug: name for name, slug in CATEGORIES}

# Города для мастера: (название, часть адреса на Авито)
POPULAR_CITIES: list[tuple[str, str]] = [
    ("Москва", "moskva"), ("Санкт-Петербург", "sankt-peterburg"), ("Московская обл.", "moskovskaya_oblast"),
    ("Новосибирск", "novosibirsk"), ("Екатеринбург", "ekaterinburg"), ("Казань", "kazan"),
    ("Нижний Новгород", "nizhniy_novgorod"), ("Краснодар", "krasnodar"), ("Самара", "samara"),
    ("Ростов-на-Дону", "rostov-na-donu"), ("Уфа", "ufa"), ("Челябинск", "chelyabinsk"), ("Омск", "omsk"),
    ("Пермь", "perm"), ("Воронеж", "voronezh"), ("Волгоград", "volgograd"), ("Красноярск", "krasnoyarsk"),
    ("Тюмень", "tyumen"), ("Владивосток", "vladivostok"), ("Иркутск", "irkutsk"),
]
ALL_RUSSIA = "all"

_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                      "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"], strict=True))


def city_slug(name: str) -> str:
    """Название города → часть адреса Авито («Нижний Новгород» → nizhniy_novgorod)."""
    t = name.strip().lower().replace("ё", "е")
    for title, slug in POPULAR_CITIES:
        if title.lower() == t:
            return slug
    for slug, title in _CITIES.items():
        if title.lower() == t:
            return slug
    t = re.sub(r"ий\b", "iy", t)
    t = re.sub(r"ый\b", "yy", t)
    out = "".join(_TRANSLIT.get(ch, ch) for ch in t)
    out = re.sub(r"\s+", "_", out)
    return re.sub(r"[^a-z0-9_\-]", "", out)


_CITIES |= {city_slug(name): name for names in MORE_CITIES.values() for name in names.split(", ")}


def city_title(slug: str) -> str:
    if slug == ALL_RUSSIA:
        return "Вся Россия"
    for title, s in POPULAR_CITIES:
        if s == slug:
            return title
    return _CITIES.get(slug, slug.replace("_", " ").replace("-", " ").title())


def build_search_url(city: str = ALL_RUSSIA, category: str = "", query: str = "", price_min: int | None = None,
                     price_max: int | None = None, delivery: bool = False, private: bool = False,
                     title_only: bool = False) -> str:
    path = "/" + (city or ALL_RUSSIA) + (f"/{category}" if category else "")
    params: list[tuple[str, str]] = []
    if query:
        params.append(("q", query))
    if price_min:
        params.append(("pmin", str(price_min)))
    if price_max:
        params.append(("pmax", str(price_max)))
    if delivery:
        params.append(("d", "1"))
    if private:
        params.append(("user", "1"))
    if title_only and query:
        params.append(("bt", "1"))
    params.append(("s", SORT_BY_DATE))
    return urlunparse(("https", "www.avito.ru", path, "", urlencode(params), ""))
