"""Анализ текста объявления: что продавец указал, о чём умолчал, есть ли тревожные признаки."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..avito.parser import Listing
from ..avito.urls import detect_category
from .facts import new_profile
from .lang import affirmed


def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.I)


# Тема -> регулярное выражение «продавец про это написал»
TOPICS: dict[str, re.Pattern] = {
    "condition": _rx(r"состояни", r"\bнов(ый|ая|ое|ые|ую|ого)\b", r"\bб[\\/.]?у\b", r"\bбу\b", r"идеальн", r"отличн",
                     r"хорош\w* сост", r"как нов", r"в упаковке", r"запечатан", r"не использ", r"не распечат",
                     r"царапин", r"потёрт|потерт", r"скол", r"следы использ", r"пользовал", r"с бирк", r"ношен"),
    "defects": _rx(r"дефект", r"нюанс", r"царапин", r"скол", r"трещин", r"потёрт|потерт", r"не работа", r"неисправ",
                   r"без (дефектов|нюансов|царапин|сколов)", r"битый", r"разбит", r"пятн", r"затяжк"),
    "working": _rx(r"всё работ|все работ|полностью рабоч|исправн", r"работает (отлично|идеально|без)", r"рабоч\w+ состоян"),
    "delivery": _rx(r"доставк", r"отправлю|отправка|отправим", r"почт", r"сдэк|cdek", r"boxberry|боксберри", r"\bpek\b|\bпэк\b",
                    r"самовывоз", r"только (лично|встреча)"),
    "bargain": _rx(r"торг", r"без торга", r"скидк", r"цена (окончательная|фиксированная)", r"уступлю"),
    "reason": _rx(r"причин\w* продаж", r"продаю (так как|т\.к|потому|в связи|из-за)", r"переезд", r"не подош",
                  r"купил\w* нов", r"за ненадобност", r"не пользуюсь", r"не нужен|не нужна|не нужно", r"обновил"),
    "documents": _rx(r"\bчек\w*", r"гаранти", r"документ", r"коробк", r"паспорт изделия"),
    "kit": _rx(r"комплект", r"в наборе", r"зарядк|блок питания|кабел", r"коробк", r"чехол"),
    "viewing": _rx(r"посмотреть", r"проверк\w* при", r"проверить на месте", r"встреч", r"самовывоз", r"при осмотре"),
    "location": _rx(r"\bм\.\s?\w", r"метро", r"район", r"\bул\.", r"улиц", r"возле", r"рядом с"),
    "time": _rx(r"после \d", r"вечер", r"выходн", r"в любое время", r"с \d{1,2}(:\d\d)? до \d"),
    "urgent": _rx(r"срочно", r"сегодня", r"быстро"),
    "original": _rx(r"оригинал", r"не копия", r"не реплика", r"ростест|рст\b", r"официальн", r"lux|люкс копия|реплик"),
    "size": _rx(r"размер", r"\b(xs|s|m|l|xl|xxl)\b", r"\b\d{2}(-|,|\.)?\d?\s?(р|размер)", r"рост", r"замер", r"\bеu\b|\beu\b"),
    # электроника
    "battery": _rx(r"акб", r"аккумулятор", r"ёмкост|емкост", r"\b\d{2,3}\s?%", r"батаре", r"циклов"),
    "repair": _rx(r"ремонт", r"меня\w*", r"вскрыв", r"не вскрыва", r"оригинальн\w* (экран|дисплей|детал)", r"замен"),
    "lock": _rx(r"icloud|айклауд", r"apple ?id", r"google.?аккаунт", r"отвязан", r"залочен|разлочен", r"сброшен"),
    "memory": _rx(r"\b\d{2,4}\s?(gb|гб|tb|тб)\b", r"памят"),
    # авто
    "pts": _rx(r"птс", r"эптс", r"оригинал птс", r"дубликат"),
    "owners": _rx(r"владел", r"\bодин хозяин", r"1 хозяин"),
    "accidents": _rx(r"дтп", r"не бит", r"битая|битый", r"после аварии", r"окрас", r"крашен", r"родная краска"),
    "mileage": _rx(r"пробег", r"\bкм\b", r"тыс\.? ?км"),
    "service": _rx(r"сервисн", r"\bто\b", r"обслуживал", r"масло", r"грм"),
    "legal": _rx(r"залог", r"ограничени", r"арест", r"юридически чист", r"запрет"),
    "vin": _rx(r"\bvin\b", r"вин-?код"),
    # недвижимость
    "owner_or_agent": _rx(r"собственник", r"агент", r"без посредник", r"риелтор|риэлтор"),
    "commission": _rx(r"комисси", r"без комиссии"),
    "deposit": _rx(r"залог", r"депозит", r"предоплат"),
    "utilities": _rx(r"коммунал", r"\bку\b", r"счетчик|счётчик", r"включен\w* в стоимост", r"\+ ?свет"),
    "pets": _rx(r"животн", r"питом", r"кошк|собак", r"без животных"),
    "kids_ok": _rx(r"с детьми", r"\bдет(и|ей)\b", r"без детей"),
    "term": _rx(r"длительн", r"на долгий срок", r"посуточно", r"от \d+ (мес|год)", r"на срок"),
    # животные
    "vaccines": _rx(r"привит", r"прививк", r"вакцин"),
    "pet_docs": _rx(r"ветпаспорт|вет\.? ?паспорт", r"родослов", r"метрик", r"чип", r"клеймо"),
    "age": _rx(r"\b\d+\s?(мес|месяц|недел|лет|год)", r"возраст", r"родил\w*"),
    "litter": _rx(r"лоток", r"пелёнк|пеленк", r"приучен"),
    # мебель/техника
    "dimensions": _rx(r"размер", r"габарит", r"\d{2,3}\s?(x|х|\*)\s?\d{2,3}", r"\bсм\b", r"ширин|глубин|высот"),
    "pickup": _rx(r"самовывоз", r"этаж", r"лифт", r"разбор", r"вынести|вынос", r"грузчик"),
    "smell": _rx(r"без запах", r"некурящ", r"не кур", r"без животных"),
}

# Тревожные признаки: (regex, пояснение)
RED_FLAGS: list[tuple[re.Pattern, str]] = [
    (_rx(r"предоплат", r"100\s?% ?оплат"), "Просит предоплату — платите только при получении или через Авито Доставку"),
    (_rx(r"whats ?app|вотсап|ватсап|вацап", r"телеграм|telegram|\btg\b|тг\b", r"viber|вайбер", r"пишите (на|в) (почту|личк)"),
     "Зовёт общаться вне Авито — частый приём мошенников"),
    (_rx(r"перевод\w* на карт", r"оплата на карт", r"скиньте ссылку", r"оплат\w* по ссылк"),
     "Оплата переводом/по ссылке — не переходите по ссылкам от продавца"),
    (_rx(r"только доставк", r"не встречаюсь", r"встреч\w* не", r"лично не"),
     "Только доставка, без встречи — проверьте товар при получении"),
    (_rx(r"в другом город", r"нахожусь в (?:отъезд|командировк|друг)", r"сейчас не в город", r"\bуехал", r"\bв командировк"),
     "Продавец «в другом городе» — классика мошенничества при низкой цене"),
    (_rx(r"lux ?копия|люкс ?копия|реплик|копия 1[:в]1|\b1:1\b|люкс качеств"), "Это копия/реплика, а не оригинал"),
    (_rx(r"на запчаст", r"не включается", r"утопл", r"после воды", r"\bзалит(?:а|о|ый|ая)?\b"), "Товар неисправен / на запчасти"),
]

# Для автомобилей (Дром и авто на Авито) — свои тревожные признаки
AUTO_FLAGS: list[tuple[re.Pattern, str]] = [
    (_rx(r"дубликат\w*\s+птс", r"птс\s*[-—:]?\s*дубликат", r"\bдубликат\b"),
     "ПТС — дубликат: спросите причину и сверьте историю владельцев"),
    (_rx(r"без\s+(птс|документ)", r"документ\w*\s+(утер|нет\b)", r"нет\s+птс"), "Без документов — поставить на учёт будет сложно"),
    (_rx(r"\bзалог\w*\b(?!\s+(?:успех|хорош))", r"\bкредит\w*\s+(?:еще\s+)?не\s+(закрыт|погаш|выплач)", r"\bв\s+кредите\b"),
     "Упоминается залог/кредит — проверьте авто в реестре залогов (reestr-zalogov.ru)"),
    (_rx(r"не\s+растамож", r"без\s+растаможк"), "Не растаможен — дополнительные расходы и риски"),
    (_rx(r"\bзапрет\w*\s+на\s+рег", r"\bарест"), "Есть ограничения на регистрацию — проверьте на сайте ГИБДД"),
    (_rx(r"скрутк", r"смотан\w*\s+пробег", r"пробег\s+не\s+родн"), "Пробег мог быть скручен — сверьте с историей ТО"),
    (_rx(r"\bпродаю\s+(за|для)\s+(друга|знаком|родствен)", r"не\s+мой\s+автомобил", r"по\s+доверенност"),
     "Продаёт не собственник — сделку оформляйте только с владельцем по ПТС"),
]


@dataclass
class Analysis:
    category: str
    mentioned: set[str] = field(default_factory=set)
    flags: list[str] = field(default_factory=list)
    condition: str = ""          # «новое», «б/у», «отличное» и т.п. — если удалось понять
    is_new: bool = False
    has_photo: bool = True

    def says(self, topic: str) -> bool:
        return topic in self.mentioned

    def silent(self, topic: str) -> bool:
        return topic not in self.mentioned


_CONDITION_WORDS = [
    (re.compile(r"запечатан|не распечат|в плёнке|в пленке", re.I), "новое, запечатано"),
    # «купил новый», «новая резина» — это не состояние товара: слово должно стоять отдельно или в начале фразы
    (re.compile(r"(?:\A|[.!\n]\s*)[^.!\n]{0,12}?\bнов(?:ый|ая|ое|ые)\b(?=\s*(?:[,.!\n(]|$|в\s|с\s|из\s|не\s))|"
                r"(?:абсолютно|совершенно|полностью|состояни\w*\s*[:—-]?)\s*нов", re.I), "новое"),
    (re.compile(r"как нов", re.I), "как новое"),
    (re.compile(r"идеальн", re.I), "идеальное"),
    (re.compile(r"отличн", re.I), "отличное"),
    (re.compile(r"хорош", re.I), "хорошее"),
    (re.compile(r"\bб[\\/.]?у\b|\bбу\b", re.I), "б/у"),
]


_NEW_IN_TITLE = re.compile(r"\bнов(?:ый|ая|ое|ые)\b(?!\s+год)", re.I)


def analyze(listing: Listing, search_url: str | None = None, median_price: int | None = None) -> Analysis:
    text = listing.text_blob
    category = "auto" if listing.site == "drom" else detect_category(search_url or listing.url, listing.title)
    a = Analysis(category=category, has_photo=bool(listing.image_url))
    for topic, rx in TOPICS.items():
        if rx.search(text):
            a.mentioned.add(topic)

    # Параметры со страницы объявления
    params = {k.lower(): v.lower() for k, v in listing.params.items()}
    if "состояние" in params:
        a.mentioned.add("condition")
        a.condition = params["состояние"]
    if any(k.startswith("владел") for k in params):
        a.mentioned.add("owners")
    if any(k.startswith("пробег") for k in params) or re.search(r"\d\s*(тыс\.?\s*)?км", listing.specs):
        a.mentioned.add("mileage")
    if "птс" in params or "паспорт тс" in params:
        a.mentioned.add("pts")
    if "vin или номер кузова" in params or "vin" in params:
        a.mentioned.add("vin")
    if "состояние" in params and "не бит" in params["состояние"]:
        a.mentioned.add("accidents")
    if "размер" in params:
        a.mentioned.add("size")
    if any(k in params for k in ("встроенная память", "объём встроенной памяти", "память")):
        a.mentioned.add("memory")
    if listing.has_delivery:
        a.mentioned.add("delivery")
    if listing.address and len(listing.address) > 15:
        a.mentioned.add("location")

    if not a.condition:
        if _NEW_IN_TITLE.search(listing.title):
            a.condition = "новое"
        for rx, label in _CONDITION_WORDS if not a.condition else ():
            if affirmed(rx, text):
                a.condition = label
                break
    a.is_new = a.condition.startswith("нов")

    drom = listing.site == "drom"
    for rx, why in RED_FLAGS:
        if not affirmed(rx, text):       # «без предоплаты», «в WhatsApp не общаюсь» — это не тревожный признак
            continue
        if drom and why.startswith("Зовёт общаться"):
            continue  # на Дроме звонить и писать в мессенджеры — норма
        if drom and why.startswith("Просит предоплату"):
            why = "Просит предоплату или «бронь» — не переводите деньги до осмотра машины и проверки документов"
        a.flags.append(why)
    if category == "auto":
        for rx, why in AUTO_FLAGS:
            if affirmed(rx, text) and why not in a.flags:
                a.flags.append(why)
    if median_price and listing.price and listing.price < median_price * 0.45:
        a.flags.append("Цена более чем вдвое ниже обычной по этому поиску — будьте осторожны")
    if median_price and listing.price and listing.price < median_price * 0.8 and new_profile(listing):
        a.flags.append("Профиль продавца совсем новый и без отзывов, а цена заметно ниже обычной — платите только после осмотра")
    if not listing.description and listing.is_full:
        a.flags.append("Нет описания — расспросите продавца подробнее")
    return a


# Что важно знать покупателю в каждой категории (тема -> как назвать в подсказке)
KEY_TOPICS: dict[str, list[tuple[str, str]]] = {
    "phones": [("condition", "состояние"), ("battery", "ёмкость АКБ"), ("repair", "был ли ремонт"),
               ("lock", "отвязку от аккаунта"), ("kit", "комплект"), ("documents", "чек/гарантию")],
    "auto": [("pts", "ПТС"), ("owners", "число владельцев"), ("accidents", "ДТП и окрасы"),
             ("mileage", "пробег"), ("legal", "залог/ограничения")],
    "realty": [("owner_or_agent", "собственник или агент"), ("commission", "комиссию"),
               ("deposit", "залог"), ("utilities", "коммуналку"), ("term", "срок аренды")],
    "clothes": [("condition", "состояние"), ("size", "размер/замеры"), ("original", "оригинальность")],
    "home": [("condition", "состояние"), ("working", "исправность"), ("dimensions", "габариты"),
             ("pickup", "условия вывоза")],
    "animals": [("age", "возраст"), ("vaccines", "прививки"), ("pet_docs", "документы")],
    "kids": [("condition", "состояние"), ("kit", "комплект"), ("delivery", "доставку")],
    "sport": [("condition", "состояние"), ("size", "размер/рост"), ("delivery", "доставку")],
    "general": [("condition", "состояние"), ("reason", "причину продажи"), ("delivery", "доставку")],
}


def missing_info(a: Analysis) -> list[str]:
    """Что продавец не указал — по-человечески, для подсказки в карточке."""
    out = [label for topic, label in KEY_TOPICS.get(a.category, KEY_TOPICS["general"]) if a.silent(topic)]
    # «состояние» считаем указанным, если в параметрах есть «новое»
    if a.condition and "состояние" in out:
        out.remove("состояние")
    return out
