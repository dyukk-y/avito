"""🧹 Фильтр шлака: отсеивает мусорные объявления до того, как они попадут в уведомления.

Каждое правило объяснимо: бот запоминает причину отсева, и её видно в «🧹 Отсеянное».
Для Авито и Дрома свои наборы правил и свои уровни строгости; у любого отслеживания можно задать собственный набор.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from ..avito.parser import Listing
from .cars import is_damaged


def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.I)


@dataclass(frozen=True)
class Rule:
    key: str
    label: str        # коротко, для кнопки
    hint: str         # что именно отсеивается
    sites: tuple[str, ...]


RULES: dict[str, Rule] = {r.key: r for r in [
    Rule("scam", "🕵️ Мошенники", "предоплата, «пишите в WhatsApp/Telegram», «я в другом городе», оплата по ссылке",
         ("avito", "drom")),
    Rule("noprice", "❓ Без цены / цена-заглушка", "«цена не указана», 1 ₽, 123 ₽, 9 999 999 ₽", ("avito", "drom")),
    Rule("repost", "♻️ Перевыложенные", "то же объявление выложили заново (то же название, цена и место)",
         ("avito", "drom")),
    Rule("dupe", "🔁 Повторы из других поисков", "уже присылал в другом вашем отслеживании", ("avito", "drom")),
    Rule("wanted", "🙋 «Куплю», выкуп, услуги", "«куплю», «выкуп», «скупка», ремонт и услуги вместо продажи",
         ("avito", "drom")),
    Rule("accessory", "🧩 Аксессуары вместо товара", "чехлы, стёкла, коробки, запчасти, муляжи — когда ищете сам товар",
         ("avito",)),
    Rule("rent", "🔑 Аренда вместо продажи", "«сдам», «аренда», «прокат» в поиске покупки", ("avito",)),
    Rule("swap", "🔄 Только обмен", "«только обмен», «меняю на…» без продажи", ("avito", "drom")),
    Rule("shops", "🏪 Магазины и перекупы", "компании, «в наличии», опт, рассрочка, trade-in, «реквизиты проверены»",
         ("avito",)),
    Rule("relevance", "🎯 Не по запросу", "в названии нет слов из вашего запроса (Авито подмешивает похожее)",
         ("avito",)),
    Rule("cheap", "🎣 Подозрительно дёшево", "цена в 2,5+ раза ниже медианы — частая приманка мошенников",
         ("avito", "drom")),
    Rule("dealers", "🏢 Автосалоны и кредит", "салоны, дилеры, кредит, trade-in, «одобрение 99%»", ("drom", "avito_auto")),
    Rule("docs", "📄 Проблемы с документами", "без ПТС/документов, запрет, арест, залог, не растаможен",
         ("drom", "avito_auto")),
    Rule("damaged", "💥 Битые и не на ходу", "битые, после ДТП, не на ходу, на запчасти, утопленники",
         ("drom", "avito_auto")),
    Rule("auction", "🚢 Под заказ", "«под заказ», аукционы, «без пробега по РФ», из-за рубежа", ("drom", "avito_auto")),
    Rule("rhd", "↩️ Правый руль", "автомобили с правым рулём", ("drom", "avito_auto")),
    Rule("nophoto", "🖼 Без фото", "объявления без фотографий в выдаче", ("avito", "drom")),
]}

LEVELS = ("off", "base", "strict")
LEVEL_TITLES = {"off": "выключен", "base": "базовый", "strict": "строгий", "custom": "свой набор"}
PRESETS: dict[str, dict[str, frozenset[str]]] = {
    "avito": {
        "off": frozenset(),
        "base": frozenset({"scam", "noprice", "repost", "dupe", "wanted", "accessory", "rent"}),
        "strict": frozenset({"scam", "noprice", "repost", "dupe", "wanted", "accessory", "rent", "swap", "shops",
                             "relevance", "cheap", "dealers", "docs", "damaged", "auction"}),
    },
    "drom": {
        "off": frozenset(),
        "base": frozenset({"scam", "noprice", "repost", "dupe", "wanted", "docs"}),
        "strict": frozenset({"scam", "noprice", "repost", "dupe", "wanted", "docs", "swap", "cheap", "dealers",
                             "damaged", "auction"}),
    },
}
DEFAULT_LEVEL = "strict"


def rules_for(site: str, auto: bool = False) -> list[Rule]:
    """Правила, которые имеют смысл для площадки (для Авито-авто добавляются автомобильные)."""
    tags = {site} | ({"avito_auto"} if site == "avito" and auto else set())
    return [r for r in RULES.values() if tags & set(r.sites)]


def preset(site: str, level: str) -> set[str]:
    return set(PRESETS.get(site, PRESETS["avito"]).get(level, PRESETS["avito"]["strict"]))


def level_of(site: str, rules: set[str]) -> str:
    for level in LEVELS:
        if rules == preset(site, level):
            return level
    return "custom"


# --------------------------------------------------------------- признаки

SCAM_RE = _rx(
    r"только\s+(по\s+)?предоплат", r"(полн\w*|100\s?%)\s+предоплат", r"предоплат\w*\s+(100|полн)",
    r"я\s+(сейчас\s+)?(нахожусь\s+)?в\s+другом\s+город", r"сейчас\s+не\s+в\s+город",
    r"оплат\w*\s+(по|через)\s+ссылк", r"скин(ьте|у)\s+ссылк", r"отправлю\s+(только\s+)?после\s+(полной\s+)?оплат",
    r"(вышлю|отправлю)\s+\w*\s*(сдэк|почт\w*|транспортн)\w*\s+(после|по)\s+предоплат",
)
# Уход в мессенджеры — признак мошенника на Авито (там общение в чате площадки), но норма на Дроме
MESSENGER_RE = _rx(
    r"(пиш(ите|и)|звоните|связь|писать)\s+(только\s+)?(в|на)\s+(whats\s?app|ватс\s?ап|вотс\s?ап|вацап|телеграм|telegram|"
    r"\btg\b|тг\b|вайбер|viber|почту)",
    r"(whats\s?app|ватсап|вотсап|telegram|телеграм)\s*[:+@]?\s*\+?\d", r"\bt\.me/", r"wa\.me/",
)
WANTED_RE = _rx(
    r"^\s*(куплю|скупаю|скупка|выкуп(аю|им)?|ищу|приму|возьму|нужен|нужна|требуется)\b", r"\bкуплю\b",
    r"\bсрочный\s+выкуп", r"\bвыкуп\s+(авто|телефон|техник|айфон|iphone)", r"\bскупка\b",
    r"^\s*(ремонт|услуги|прошивк|разблокировк|диагностик|замена|установк)\w*\b", r"\bремонт\s+(телефон|iphone|айфон|ноутбук|техник)",
    r"\bпод\s+выкуп\b",
)
RENT_RE = _rx(r"^\s*сда(м|ю|ется)\b", r"\bв\s+аренду\b", r"^\s*аренда\b", r"\bпрокат\b", r"\bпосуточно\b",
              r"\bаренда\s+(авто|телефон|техник|приставк|ps|игр)")
SWAP_RE = _rx(r"только\s+(на\s+)?обмен", r"^\s*(меняю|обменяю|обмен)\b", r"продажи\s+нет")
SHOP_RE = _rx(
    r"реквизиты\s+проверены", r"\bв\s+наличии\s+(все|любые|много|разные)", r"\bоптом\b", r"\bопт\s+(и\s+)?розниц",
    r"\bнаш\w*\s+магазин", r"\bв\s+нашем\s+(магазине|салоне|сервисе|шоуруме)", r"интернет-магазин",
    r"\bмагазин\s+(электроники|техники|телефонов|смартфонов|айфонов|apple|одежды|обуви)",
    r"\bрассрочк", r"\btrade[\s-]?in\b|трейд[\s-]?ин", r"(возможн\w*|оформ\w*|продаж\w*)\s+в\s+кредит",
    r"кредит\s+(от|без)\s", r"гаранти\w+\s+(от\s+)?(магазин|сервис)",
    r"гаранти\w*\s+\d+\s*(дн|мес|год)\w*\s+от\s+нас", r"большой\s+выбор", r"\bширокий\s+ассортимент", r"\bшоурум",
    r"\bдоставка\s+по\s+(всей\s+)?(росси|рф)\b", r"\bскидк\w+\s+(при|для)\s+(покупк|постоянн|оптов)", r"\bООО\b",
    r"\bИП\s+[А-ЯЁ]", r"сервисный\s+центр", r"комиссионн", r"ломбард", r"\bработаем\s+(с|без)\s+выходн",
    r"\bновые\s+и\s+б/?у\b", r"\bвсе\s+(цвета|модели|объ[её]мы)\s+в\s+наличии",
)
DEALER_RE = _rx(
    # Только то, что пишет сам продавец-салон; «обслуживалась у дилера» и «брал в кредит» пишут и частники
    r"автосалон", r"\bдилерск\w+\s+центр", r"\bофициальн\w+\s+дилер\s+[A-ZА-ЯЁ«\"]", r"\bмы\s+официальн",
    r"(возможн\w*|оформ\w*|покупк\w*\s+в|продаж\w*)\s+в\s+кредит", r"кредит\s+(от|без)\s", r"\bкредит\s+\d",
    r"автокредит", r"\bнаш\w*\s+(салон|автосалон|дилерск)", r"\bв\s+наш(ем|ий)\s+салон",
    r"\bрассрочк", r"\btrade[\s-]?in\b|трейд[\s-]?ин", r"одобрени\w*\s+\d+\s*%", r"без\s+первоначальн",
    r"первоначальн\w+\s+взнос", r"\bлизинг", r"спецпредложени", r"\bвыгода\s+(до\s+)?\d", r"скидк\w+\s+(при|до)\s+\d?",
    r"гарантия\s+юридическ", r"комиссионн", r"\bООО\b", r"\bавтоцентр", r"\bавтохаус", r"\bавтомолл", r"\bмоторс\b",
    r"\bв\s+наличии\s+в\s+(салоне|автосалоне)", r"обмен\s+на\s+ваш\s+автомобил",
)
DOCS_RE = _rx(
    r"без\s+(документ|птс|эптс|док(ов|ументов)?\b)", r"документ\w*\s+(утерян|нет|отсутству)", r"\bнет\s+(птс|документ)",
    r"птс\s+(утерян|нет|отсутству)", r"\bзапрет\w*\s+(на\s+)?(рег|регистрац)", r"\bарест", r"\bв\s+залоге\b",
    r"\bзалог\s+(банк|у\s+банка)", r"не\s+растамож", r"без\s+растаможки", r"на\s+учёте\s+не\s+стоит|на\s+учете\s+не\s+стоит",
    r"\bне\s+на\s+учёте|\bне\s+на\s+учете", r"\bснят\w*\s+с\s+учёта\s+(на\s+)?утил|утилизац", r"\bкрасный\s+птс",
    r"\bабхаз", r"\bармянск\w*\s+учёт|армянск\w*\s+учет", r"\bбез\s+права\s+(регистрац|постановк)",
)
# «Машина из Японии, в РФ с 2018» — нормальная машина; отсеиваем только то, что ещё надо заказывать/везти
AUCTION_RE = _rx(r"под\s+заказ", r"\bаукцион", r"без\s+пробега\s+по\s+(рф|росси)", r"\bв\s+пути\b",
                 r"\bпривез[её]м\b", r"\bпригоним\b", r"\bдоставка\s+из\s+(японии|кореи|китая|оаэ|сша|европы)",
                 r"\bдоставим\s+(из|в\s+ваш)")
RHD_RE = _rx(r"правый\s+руль", r"\bправорук", r"\bправый\b(?=.*\bруль)")

# Аксессуары — если их нет в самом запросе, а в названии есть, это не тот товар
ACCESSORY_RE = _rx(
    r"\bчехл?(ол|ы|а|ов)?\b", r"\bстекл[оа]\b", r"\bзащитн\w+\s+(стекл|плён|плен)", r"\bпл[её]нк", r"\bбампер",
    r"\bкейс\b", r"\bкоробк[аи]\s+(от|из-под|под)", r"\bпустая\s+коробк", r"\bзарядк|\bзарядн\w+\s+(устройств|блок)",
    r"\bкабель", r"\bшнур\b", r"\bадаптер", r"\bблок\s+питания", r"\bдисплей\s+(для|на)\b", r"\bэкран\s+(для|на)\b",
    r"\bаккумулятор\s+(для|на)\b", r"\bакб\s+(для|на)\b", r"\bшлейф", r"\bкорпус\s+(для|на|от)\b", r"\bзадн\w+\s+крышк",
    r"\bмуляж", r"\bмакет\b", r"\bзапчаст", r"\bна\s+запчаст", r"\bдонор\b", r"\bплат[аы]\s+(для|от)\b",
    r"\bдержател", r"\bподставк", r"\bремеш(ок|ки)", r"\bнаклейк", r"\bскин\b", r"\bаккаунт\b", r"\bкамер[аы]\s+(для|на)\b",
    r"\bдинамик\s+(для|на)\b", r"\bкнопк[аи]\s+(для|на)\b", r"\bсим[\s-]?лот|\bлоток\s+сим", r"\bгидрогел",
)
ACCESSORY_WORDS = ("чехол", "стекло", "пленка", "плёнка", "кейс", "коробка", "зарядка", "кабель", "адаптер", "дисплей",
                   "экран", "аккумулятор", "шлейф", "корпус", "запчасти", "ремешок", "подставка", "держатель")

_PLACEHOLDER_PRICES = {1, 10, 11, 12, 99, 100, 111, 123, 321, 999, 1111, 1234, 11111, 12345, 99999, 111111, 123456,
                       999999, 1111111, 1234567, 9999999, 99999999, 999999999}

# --------------------------------------------------------------- запрос → токены

_STOP_TOKENS = {"для", "и", "или", "в", "на", "с", "со", "по", "бу", "б", "у", "новый", "новая", "новое", "новые",
                "купить", "продам", "продаю", "цена", "дешево", "дёшево", "недорого", "срочно", "the", "a", "of"}
ALIASES: dict[str, tuple[str, ...]] = {
    "iphone": ("айфон",), "айфон": ("iphone",), "ipad": ("айпад",), "айпад": ("ipad",),
    "macbook": ("макбук", "mac book"), "макбук": ("macbook",), "airpods": ("аирподс", "эйрподс", "air pods"),
    "аирподс": ("airpods",), "эйрподс": ("airpods",), "samsung": ("самсунг",), "самсунг": ("samsung",),
    "xiaomi": ("сяоми", "ксиоми", "mi"), "сяоми": ("xiaomi",), "ксиоми": ("xiaomi",), "redmi": ("редми",),
    "редми": ("redmi",), "galaxy": ("галакси",), "галакси": ("galaxy",), "honor": ("хонор",), "хонор": ("honor",),
    "huawei": ("хуавей", "хуавэй"), "хуавей": ("huawei",), "pro": ("про",), "про": ("pro",), "max": ("макс",),
    "макс": ("max",), "plus": ("плюс", "+"), "плюс": ("plus", "+"), "mini": ("мини",), "мини": ("mini",),
    "playstation": ("ps", "плейстейшен", "пс"), "плейстейшен": ("playstation", "ps"), "ps": ("playstation", "пс"),
    "пс": ("ps", "playstation"), "xbox": ("иксбокс",), "иксбокс": ("xbox",), "nintendo": ("нинтендо",),
    "нинтендо": ("nintendo",), "switch": ("свитч",), "свитч": ("switch",), "dyson": ("дайсон",), "дайсон": ("dyson",),
    "apple": ("эпл", "эппл"), "sony": ("сони",), "сони": ("sony",), "watch": ("вотч", "часы"), "часы": ("watch",),
    "ноутбук": ("laptop", "notebook"), "телефон": ("смартфон", "phone"), "смартфон": ("телефон",),
    "велосипед": ("велик", "bike"), "диван": ("софа",), "lego": ("лего",), "лего": ("lego",),
}


def _norm(text: str) -> str:
    """Нижний регистр, ё→е, «ps5» → «ps 5», «iphone13» → «iphone 13»."""
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"(?<=[a-zа-я])(?=\d)|(?<=\d)(?=[a-zа-я])", " ", text)


def query_tokens(query: str) -> list[str]:
    words = re.findall(r"[a-zа-я0-9+]+", _norm(query))
    return [w for w in words if w not in _STOP_TOKENS and (len(w) >= 2 or w.isdigit())]


def _fuzzy_in(word: str, text_words: list[str]) -> bool:
    """Допускаем опечатку в запросе: «кросовки» ≈ «кроссовки»."""
    if len(word) < 5:
        return False
    return any(abs(len(w) - len(word)) <= 2 and SequenceMatcher(None, word, w).ratio() >= 0.82 for w in text_words)


def _token_in(token: str, text: str, text_words: list[str] | None = None) -> bool:
    if token.isdigit():
        return re.search(rf"(?<!\d){token}(?!\d)", text) is not None
    for v in (token, *ALIASES.get(token, ())):
        if v.isdigit():
            if re.search(rf"(?<!\d){v}(?!\d)", text):
                return True
            continue
        stem = v if len(v) <= 4 else v[:max(4, len(v) - 2)]   # «диван» ~ «дивана», «угловой» ~ «угловая»
        if stem in text:
            return True
    words = text_words if text_words is not None else re.findall(r"[a-zа-я0-9]+", text)
    return _fuzzy_in(token, words)


def relevance_miss(title: str, tokens: list[str]) -> list[str]:
    """Каких слов запроса нет в названии."""
    text = _norm(title)
    words = re.findall(r"[a-zа-я0-9]+", text)
    return [t for t in tokens if not _token_in(t, text, words)]


def _first_hit(tokens: list[str], text: str) -> int:
    """Позиция первого слова запроса в тексте (или -1)."""
    best = -1
    for t in tokens:
        for v in (t, *ALIASES.get(t, ())):
            stem = v if len(v) <= 4 or v.isdigit() else v[:max(4, len(v) - 2)]
            pos = text.find(stem)
            if pos >= 0 and (best < 0 or pos < best):
                best = pos
    return best


BROKEN_RE = _rx(r"на\s+запчаст", r"\bдонор\b", r"не\s+включается", r"не\s+работает", r"\bзалит\w*\b", r"\bутоплен")


def is_accessory(title: str, query: str) -> bool:
    """«Чехол для iPhone 13» — аксессуар; «iPhone 13 + чехол в подарок» — сам товар."""
    q = _norm(query)
    if any(w in q for w in ACCESSORY_WORDS) or ACCESSORY_RE.search(q):
        return False                       # человек сам ищет чехол/запчасть
    t = _norm(title)
    if BROKEN_RE.search(t) and not BROKEN_RE.search(q):
        return True
    m = ACCESSORY_RE.search(t)
    if not m:
        return False
    first = _first_hit(query_tokens(query), t)
    return first < 0 or m.start() < first


# --------------------------------------------------------------- проверка

@dataclass
class JunkContext:
    site: str = "avito"
    query: str = ""                       # текст запроса (Авито) или модель (Дром)
    is_auto: bool = False                 # отслеживание автомобилей на Авито
    median: int | None = None             # медиана цен этого поиска
    seen_fp: set[str] = field(default_factory=set)       # отпечатки недавно виденных объявлений
    elsewhere: set[str] = field(default_factory=set)     # ID, уже присланные в других отслеживаниях пользователя


def fingerprint(l: Listing) -> str:
    """Отпечаток объявления — одинаков у перевыложенного объявления с новым ID."""
    title = re.sub(r"[^a-zа-я0-9]+", "", l.title.lower().replace("ё", "е"))
    specs = re.sub(r"[^a-zа-я0-9]+", "", (l.specs or "").lower())[:60]
    addr = re.sub(r"[^a-zа-я0-9]+", "", (l.address or "").lower())[:40]
    return f"{l.site}|{title[:80]}|{l.price or 0}|{specs}|{addr}"[:250]


def junk_reason(l: Listing, rules: set[str], ctx: JunkContext) -> str:
    """Причина отсева (по-русски) или пустая строка, если объявление нормальное."""
    if not rules:
        return ""
    title = l.title or ""
    blob = f"{title}\n{l.specs}\n{l.description}\n{l.seller}\n{l.seller_type}"
    q = (ctx.query or "").lower()

    if "dupe" in rules and l.item_id in ctx.elsewhere:
        return "уже присылал в другом поиске"
    if "repost" in rules and fingerprint(l) in ctx.seen_fp:
        return "перевыложено"
    if "noprice" in rules and (l.price is None or l.price in _PLACEHOLDER_PRICES or l.price < 50):
        return "без цены / цена-заглушка"
    if "wanted" in rules and WANTED_RE.search(title) and not WANTED_RE.search(q):
        return "«куплю» / выкуп / услуги"
    if "scam" in rules and (SCAM_RE.search(blob) or (ctx.site != "drom" and MESSENGER_RE.search(blob))):
        return "признаки мошенничества"
    if "rent" in rules and RENT_RE.search(title) and not RENT_RE.search(q):
        return "аренда, а не продажа"
    if "swap" in rules and SWAP_RE.search(f"{title}\n{l.description}"):
        return "только обмен"
    if "accessory" in rules and q and is_accessory(title, q):
        return "аксессуар/запчасть, а не сам товар"
    if "relevance" in rules and q:
        tokens = query_tokens(q)
        miss = relevance_miss(f"{title} {l.specs}", tokens)
        # допускаем одно пропущенное «уточняющее» слово в длинном запросе, но не цифры (модель/объём)
        if miss and (len(miss) > (1 if len(tokens) >= 4 else 0) or any(m.isdigit() for m in miss)):
            return "не по запросу"
    is_company = l.seller_type.lower() in {"компания", "магазин", "дилер", "автосалон"}
    car = ctx.site == "drom" or ctx.is_auto
    if "shops" in rules and not car and (is_company or SHOP_RE.search(blob)):
        return "магазин / перекуп"
    if "dealers" in rules and car and (is_company or DEALER_RE.search(blob)):
        return "автосалон / кредит"
    if car:
        if "docs" in rules and DOCS_RE.search(blob):
            return "проблемы с документами"
        if "damaged" in rules and is_damaged(blob):
            return "битый / не на ходу"
        if "auction" in rules and AUCTION_RE.search(blob):
            return "под заказ / аукцион"
        if "rhd" in rules and RHD_RE.search(blob):
            return "правый руль"
    if "cheap" in rules and ctx.median and l.price and l.price * 2.5 < ctx.median:
        return "подозрительно дёшево"
    if "nophoto" in rules and not l.image_url:
        return "без фото"
    return ""
