"""🧹 Фильтр шлака: отсеивает мусорные объявления до того, как они попадут в уведомления.

Три принципа:
1. Каждое правило объяснимо: причина отсева сохраняется и видна в «🗑 Отсеяно», любое объявление можно вернуть.
2. Слова понимаются в контексте (см. lang.py): «не в залоге» и «брал в кредит» — не повод прятать объявление.
3. Для магазинов и салонов нужны УЛИКИ, а не одно слово: один сильный признак или два слабых.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..avito.parser import Listing
from .cars import is_damaged
from .lang import affirmed, count_affirmed, first_hit, missing_tokens, norm, query_tokens, rx, variants_in


@dataclass(frozen=True)
class Rule:
    key: str
    label: str        # коротко, для кнопки
    hint: str         # что именно отсеивается
    sites: tuple[str, ...]
    reason: str       # что увидит пользователь в «Отсеяно»


_ALL = ("avito", "drom")
_CARS = ("drom", "avito_auto")
RULES: dict[str, Rule] = {r.key: r for r in [
    Rule("scam", "🕵️ Мошенники", "предоплата, увод в мессенджер, «я в другом городе», оплата по ссылке", _ALL,
         "признаки мошенничества"),
    Rule("noprice", "❓ Без цены / заглушка", "«цена не указана», 1 ₽, 123 ₽, 1 111 111 ₽", _ALL, "без цены / цена-заглушка"),
    Rule("repost", "♻️ Перевыложенные", "то же объявление выложили заново (те же название, цена, место и продавец)", _ALL,
         "перевыложено"),
    Rule("dupe", "🔁 Повторы", "уже присылал в другом вашем отслеживании", _ALL, "уже присылал в другом поиске"),
    Rule("wanted", "🙋 «Куплю», услуги", "«куплю», «выкуп», «скупка», ремонт и услуги вместо продажи", _ALL,
         "«куплю» / выкуп / услуги"),
    Rule("accessory", "🧩 Аксессуары", "чехлы, дисплеи, коробки, запчасти, муляжи — когда ищете сам товар", ("avito",),
         "аксессуар/запчасть, а не сам товар"),
    Rule("copy", "🎭 Копии и реплики", "«копия», «реплика», «1:1», «люкс» вместо оригинала", ("avito",), "копия / реплика"),
    Rule("locked", "🔒 Заблокированные", "iCloud lock, забытый пароль, «на обход»", ("avito",), "заблокированное устройство"),
    Rule("broken", "💔 Неисправные", "не включается, разбит, залит, на запчасти", ("avito",), "неисправное / на запчасти"),
    Rule("rent", "🔑 Аренда", "«сдам», «аренда», «прокат» в поиске покупки", ("avito",), "аренда, а не продажа"),
    Rule("swap", "🔄 Только обмен", "«только обмен», «меняю на…» без продажи", _ALL, "только обмен"),
    Rule("shops", "🏪 Магазины, перекупы", "компании, опт, рассрочка, trade-in, «все цвета в наличии»", ("avito",),
         "магазин / перекуп"),
    Rule("relevance", "🎯 Не по запросу", "в названии нет слов из вашего запроса (Авито подмешивает похожее)", ("avito",),
         "не по запросу"),
    Rule("variant", "📐 Другая версия", "ищете iPhone 13 — не присылать 13 Pro, 13 mini; RTX 3060 — не 3060 Ti",
         ("avito",), "другая версия модели"),
    Rule("cheap", "🎣 Слишком дёшево", "в 2,5+ раза дешевле таких же — частая приманка мошенников", _ALL,
         "подозрительно дёшево"),
    Rule("dealers", "🏢 Автосалоны, кредит", "салоны, дилеры, кредит, trade-in, «одобрение 99%»", _CARS,
         "автосалон / кредит"),
    Rule("docs", "📄 Документы", "без ПТС, запрет, арест, залог, не растаможен", _CARS, "проблемы с документами"),
    Rule("damaged", "💥 Битые, не на ходу", "после ДТП, не на ходу, на запчасти, утопленники", _CARS, "битый / не на ходу"),
    Rule("auction", "🚢 Под заказ", "«под заказ», «привезём», «без пробега по РФ»", _CARS, "под заказ / аукцион"),
    Rule("rhd", "↩️ Правый руль", "автомобили с правым рулём", _CARS, "правый руль"),
    Rule("nophoto", "🖼 Без фото", "объявления без фотографий", _ALL, "без фото"),
]}
RULE_BY_REASON = {r.reason: r.key for r in RULES.values()}

LEVELS = ("off", "base", "strict")
LEVEL_TITLES = {"off": "выключен", "base": "базовый", "strict": "строгий", "custom": "свой набор"}
_AV_BASE = {"scam", "noprice", "repost", "dupe", "wanted", "accessory", "copy", "locked", "rent"}
_DR_BASE = {"scam", "noprice", "repost", "dupe", "wanted", "docs"}
PRESETS: dict[str, dict[str, frozenset[str]]] = {
    "avito": {
        "off": frozenset(),
        "base": frozenset(_AV_BASE),
        "strict": frozenset(_AV_BASE | {"broken", "swap", "shops", "relevance", "cheap", "dealers", "docs", "damaged",
                                        "auction"}),
    },
    "drom": {
        "off": frozenset(),
        "base": frozenset(_DR_BASE),
        "strict": frozenset(_DR_BASE | {"swap", "cheap", "dealers", "damaged", "auction"}),
    },
}
# Наборы прошлой версии: если у пользователя сохранён такой список, это «базовый»/«строгий», а не «свой набор» —
# новые правила подключатся сами
_OLD_BASE = {"scam", "noprice", "repost", "dupe", "wanted", "accessory", "rent"}
LEGACY_PRESETS: dict[str, dict[str, set[str]]] = {
    "avito": {"base": _OLD_BASE, "strict": _OLD_BASE | {"swap", "shops", "relevance", "cheap", "dealers", "docs",
                                                        "damaged", "auction"}},
    "drom": {},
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

SCAM_RE = rx(
    r"(?:только|нужна|требуется|обязательн\w+|полн\w+|100\s?%)\s+(?:по\s+)?предоплат", r"предоплат\w*\s+(?:100|полн|обязат|за\s+брон)",
    r"\bбронь?\w*\s+(?:по|за|через|после)\s+(?:предоплат|перевод|оплат)", r"\bвн(?:ести|есите|осите)\s+(?:предоплат|залог\s+за\s+брон)",
    r"\bв\s+другом\s+город", r"сейчас\s+не\s+в\s+город", r"оплат\w*\s+(?:по|через)\s+ссылк",
    r"(?:скин|пришл|отправл)\w*\s+(?:вам\s+)?ссылк", r"(?:отправ|вышл)\w*\s+(?:\w+\s+){0,2}(?:только\s+)?после\s+(?:полной\s+|100\s?%\s+)?(?:пред)?оплат",
    r"(?:вышлю|отправлю)\s+(?:\w+\s+){0,2}по\s+предоплат", r"\bоплата\s+только\s+(?:переводом|на\s+карт)",
)
# Уход в мессенджеры — признак мошенника на Авито (там общение в чате площадки), но норма на Дроме
_MSG = r"(?:whats?\s?app|ватс\s?апп?|вотс\s?апп?|вацап\w*|воцап|телеграмм?\w*|telegram|\btg\b|\bтг\b|\bтелег[уе]\b|вайбер|viber)"
MESSENGER_RE = rx(
    rf"\b(?:пиш|звон|связ|писать|отвеча|общени|вопрос|жду|контакт)\w*\s+(?:[\w-]+\s+){{0,2}}(?:в|на)\s+(?:{_MSG}|max\b|макс\b)",
    rf"{_MSG}\s*[:+@—-]*\s*(?:\+?\d[\d\s()-]{{6,}}|@\w+)", r"\bt\.me/", r"\bwa\.me/",
)
WANTED_RE = rx(
    r"^\s*(?:куплю|скупаю|скупка|выкуп(?:аю|им)?|ищу|приму|возьму|нужен|нужна|требуется)\b", r"\bкуплю\b",
    r"\bсрочный\s+выкуп", r"\bвыкуп\s+(?:авто|машин|телефон|техник|айфон|iphone)", r"\bскупка\b",
    r"^\s*(?:ремонт|услуги|прошивка|разблокировка|диагностика|замена|установка|настройка|чистка|доставка|сборка|перетяжка|изготовление|пошив|реставрация|вывоз)\b(?!\s*набор)",
    r"\bремонт\s+(?:телефон|iphone|айфон|ноутбук|техник)", r"\bпод\s+выкуп\b",
)
RENT_RE = rx(r"^\s*сда(?:м|ю|ется)\b", r"\bв\s+аренду\b", r"\bаренда\b", r"^\s*прокат\b|\b(?:в|на)\s+прокат\b", r"\bпосуточно\b")
SWAP_RE = rx(r"\bтолько\s+(?:на\s+)?обмен\b", r"\A\s*(?:меняю|обменяю|обмен)\b", r"\bпродажи\s+нет\b", r"\bменяю\s+на\b(?!.*прода)",
             r"\bне\s+прода(?:ю|жа)[\s,]+(?:а\s+)?(?:только\s+)?(?:меня|обмен)")

# --- магазины: сильные признаки (хватит одного) и слабые (нужно два)
SHOP_STRONG = [rx(p) for p in (
    r"реквизиты\s+проверены", r"\bв\s+наличии\s+(?:все|любые|много|разные|более|большо)", r"\bвсе\s+(?:цвета|модели|объемы)\b",
    r"\bоптом\b|\bопт\s+(?:и\s+|от\s+)", r"\b(?:наш\w*|нашем|нашего)\s+(?:магазин|салон|сервис|шоурум|склад|офис)",
    r"интернет-?\s?магазин", r"^\s*магазин\b|\bмагазин\s+(?:электроники|техники|телефонов|смартфонов|айфонов|apple|одежды|обуви|«)",
    r"\bрассрочк", r"\btrade[\s-]?in\b|\bтрейд[\s-]?ин", r"(?:возможн\w*|оформ\w*|продаж\w*|покупк\w*)\s+в\s+кредит", r"\bкредит\s+(?:от|без)\s",
    r"\bгаранти\w+\s+(?:\d+\s*\w+\s+)?от\s+(?:нас|магазина)\b|\b(?:даем|предоставляем|наша)\s+гаранти", r"\bбольшой\s+выбор",
    r"\bширокий\s+ассортимент|\bассортимент\w*\b", r"\bшоурум", r"\bработаем\s+(?:с|без|ежедневно)\b", r"\bновые\s+и\s+б/?у\b",
    r"уточня\w+\s+(?:\w+\s+)?наличи", r"\b(?:скупаем|выкупаем|принимаем\s+в\s+зачет|выкупим)\b", r"\bнаши\s+(?:менеджер|мастер|специалист|цены)",
    r"\bмы\s+(?:предлагаем|продаем|являемся|гарантируем|работаем)", r"\bпод\s+заказ\s+(?:любы|за\s+\d)",
)]
SHOP_WEAK = [rx(p) for p in (
    r"\bООО\b", r"(?-i:\bИП\s+[А-ЯЁ])", r"\bв\s+наличии\b", r"\bдоставка\s+по\s+(?:всей\s+)?(?:росси|рф)", r"сервисный\s+центр\b",
    r"\bкомиссионн", r"\bломбард\b", r"\bскидк\w+\s+(?:постоянн|оптов|от\s+\d|до\s+\d)", r"\bгаранти\w+\s+\d+\s*(?:дн|мес|год)",
    r"\bменеджер", r"\b(?:график|часы|режим)\s+работы|\bежедневно\s+с\s+\d", r"\bцена\s+(?:указана\s+)?за\s+наличн|при\s+оплате\s+наличн",
    r"\bакция\b", r"\bкаждый\s+(?:аппарат|телефон|товар)", r"\bу\s+нас\b", r"\bпредпродажн", r"\bдругие\s+(?:модели|товары)\s+в\s+(?:профил|магазин)",
    r"\bпроверен\w*\s+магазин", r"\bбезналичн|\bс\s+ндс\b", r"\bнизк\w+\s+цен",
)]
# --- автосалоны
DEALER_STRONG = [rx(p) for p in (
    r"\bавтосалон", r"\bдилерск\w+\s+центр", r"\bофициальный\s+дилер\b", r"\bмы\s+официальн",
    r"(?:возможн\w*|оформ\w*|покупк\w*|продаж\w*)\s+в\s+кредит", r"\bкредит\s+(?:от|без|под|за)\s|\bкредит\s+\d", r"\bавтокредит",
    r"\bнаш\w*\s+(?:салон|автосалон|дилерск|стоянк|площадк)", r"\bрассрочк", r"\btrade[\s-]?in\b|\bтрейд[\s-]?ин", r"\bодобрени\w*\s+(?:\w+\s+)?\d+\s*%",
    r"без\s+первоначальн|первоначальн\w+\s+взнос", r"\bлизинг", r"\bспецпредложени", r"\bвыгод\w+\s+(?:до\s+)?\d",
    r"\bскидк\w+\s+(?:до\s+|от\s+)?\d{2,}", r"гаранти\w+\s+юридическ", r"\bкомиссионн\w+\s+(?:продаж|автомоб|площад|магазин)", r"\bавтоцентр|\bавтохаус|\bавтомолл",
    r"обмен\s+на\s+ваш\w*\s+авто", r"\b(?:более|свыше)\s+\d+\s+(?:авто|машин)", r"\bмы\s+(?:предлагаем|продаем|работаем|профессиональн)",
)]
DEALER_WEAK = [rx(p) for p in (
    r"\bООО\b", r"\bв\s+наличии\b", r"\bменеджер", r"\b(?:график|часы|режим)\s+работы|\bежедневно\s+с\s+\d", r"\bкредит", r"\bакция\b",
    r"\bпредпродажн", r"\bдиагностик\w+\s+по\s+\d+", r"\bмоторс\b", r"\bс\s+ндс\b", r"\bу\s+нас\b", r"\bуточня\w+\s+наличи", r"\bкомиссионн",
)]
DOCS_RE = rx(
    r"\bбез\s+(?:документ|птс|эптс|доков)", r"\bдокумент\w*\s+(?:утер|нет\b|отсутству|у\s+банка)", r"\bнет\s+(?:птс|документ)",
    r"\bптс\s+(?:утер|нет\b|отсутству|у\s+банка)", r"\bзапрет\w*\s+(?:на\s+)?рег", r"\b(?:под\s+)?арест", r"\bв\s+залоге\b",
    r"\bзалог\w*\s+(?:банк|у\s+банка)", r"\bне\s+растамож", r"\bбез\s+растаможк", r"\bна\s+учете?\s+не\s+стоит", r"\bне\s+на\s+учете",
    r"\b(?:под|на)\s+утилиз|\bутилизирован|\bутил\w*\s+(?:сбор\s+)?не\s+(?:уплачен|оплачен)", r"\bкрасный\s+птс", r"\bабхаз|\bармянск\w*\s+учет",
    r"\bбез\s+права\s+(?:регистрац|постановк)", r"\bпоставить\s+на\s+учет\s+(?:нельзя|невозможно)",
)
# «Машина из Японии, в РФ с 2018», «есть аукционный лист» — нормальная машина; отсеиваем то, что ещё надо заказывать и везти
AUCTION_RE = rx(r"\b(?:авто\w*|машин\w*|привоз\w*|привез\w*|доставк\w*|поставк\w*|заказ)\s+(?:\w+\s+){0,2}под\s+заказ", r"\A[^\n]*под\s+заказ",
                r"\bпод\s+заказ\s+(?:из|с|от|любы|за)\b", r"\bпредзаказ", r"\bподбер[еу]\w*\s+(?:\w+\s+){0,2}(?:с|на)\s+аукцион",
                r"\bбез\s+пробега\s+по\s+(?:рф|росси|снг)", r"\b(?:авто\w*|машин\w*|сейчас|уже)\s+в\s+пути\b|,\s*в\s+пути\b", r"\bпривезем\b|\bпригоним\b",
                r"\bдоставка\s+из\s+(?:япони|коре|кита|оаэ|сша|европ|грузи)", r"\bдоставим\s+(?:из|в\s+ваш)", r"\bстоимость\s+(?:\w+\s+)?под\s+ключ")
RHD_RE = rx(r"\bправый\s+руль", r"\bправорук", r"\bруль\s*[:—-]?\s*прав")

COPY_RE = rx(r"\bреплик", r"\bлюкс\s*(?:копи|качеств)|\blux\s*(?:copy|копи|качеств)|качеств\w+\s+(?:люкс|lux)", r"\b1\s?:\s?1\b|\bодин\s+в\s+один\b",
             r"\bкопи[яиюе]\b(?!\s+(?:чек|птс|паспорт|документ|договор|сертифик|стс|накладн|гарант|ключ|вин|vin))", r"\bподделк", r"\bпаль\b",
             r"\bне\s+оригинал(?:ьн\w+)?\b(?!\w*\s+(?:заряд|кабел|короб|чехл|наушн|экран|диспл|акб|аккум))")
LOCKED_RE = rx(r"\b(?:icloud|айклауд)\w*\s*-?\s*(?:lock|лок|блок)", r"\bзаблокирован\w*", r"\bзалочен\w*\s+(?:на\s+)?(?:icloud|айклауд|аккаунт|оператор)?",
               r"\bна\s+(?:чуж\w+\s+)?(?:icloud|айклауд)\w*\b", r"\bне\s+отвяз", r"\bпарол\w+\s+(?:неизвест|забы|не\s+зна)|\bзабы\w+\s+парол",
               r"\b(?:bypass|байпас)|\bобход\w*\s+(?:активац|icloud|айклауд|блокиров)", r"\bактивационн\w+\s+блок|\bfrp\b")
BROKEN_RE = rx(r"\bна\s+(?:запчаст|детал)", r"\bпо\s+запчаст", r"\bдонор\b", r"\bне\s+(?:включа|работа|заряжа|загружа|запуска)(?:ет|ют)\w*",
               r"\bзалит(?:а|о|ый|ая)?\b", r"\bутоп(?:лен|ленник)\w*", r"\bразбит\w*", r"\bнерабоч", r"\bнеисправ(?:ен|на|но|ный|ная|ное|ные)\b",
               r"\bпод\s+(?:восстановлен|ремонт|разбор)", r"\bв\s+(?:разбор|ремонт\s+или)", r"\bтребу\w+\s+(?:\w+\s+)?ремонт", r"\bсгорел|\bумер(?:ла|ло)?\b",
               r"\b(?:экран|диспле\w*|сенсор|тачскрин|матриц\w*|плат[аы]|материнк\w*)\s+(?:\w+\s+)?под\s+замен",
               r"\bнет\s+(?:face|фейс)\s*-?\s*(?:id|айди)")

# Аксессуары — если слово стоит ДО названия товара, это не сам товар («Чехол iPhone 13»), а после — подарок к нему
ACCESSORY_RE = rx(
    r"\bчехл?(?:ол|ы|а|ов)?\b", r"\bстекл[оа]\b", r"\bпленк", r"\bбампер", r"\bкейс\b", r"\bкоробк[аи]\b", r"\bпуст\w+\s+коробк",
    r"\bзарядк|\bзарядн\w+\s+(?:устройств|блок)", r"\bкабель", r"\bшнур\b", r"\bадаптер", r"\bпереходник", r"\bблок\s+питания",
    r"\bдиспле\w*\b", r"\bэкран\b", r"\bматриц[аы]\b", r"\bтачскрин", r"\bаккумулятор", r"\bакб\b", r"\bбатаре[яи]\b", r"\bшлейф", r"\bкорпус\b",
    r"\bрамк[аи]\b", r"\b(?:задн\w+\s+)?крышк[аи]\b", r"\bмуляж", r"\bмакет\b", r"\bзапчаст", r"\bразборк?[аеу]?\b", r"\bплат[аы]\b", r"\bдержател", r"\bподставк",
    r"\bкронштейн", r"\bремеш(?:ок|ки)|\bбраслет\b", r"\bнаклейк", r"\bскин\b", r"\bаккаунт\b", r"\bгидрогел",
    r"\bсим[\s-]?лот|\bлоток\s+сим", r"\b(?:камер[аы]|динамик|кнопк[аи]|наушник\w*|модул[ьи]|антенн[аы]|вибромотор|микрофон|клавиатур[аы]|кулер|"
    r"петл[яи]|радиатор|фар[аы]|дверь|капот|крыло|двигатель|колес[ао]|диск[иа]?|шин[аы]|коврик\w*|накладк\w*|игр[аыу]|геймпад|джойстик|сумк[аи])"
    r"\s+(?:для|на|от|к|из)\b",
)
_CAR_PARTS_RE = rx(r"\b(?:двигатель|мотор|двс|акпп|мкпп|кпп|вариатор|коробка\s+передач|бампер|капот|крыло|дверь|фар[аы]|радиатор|стартер|генератор|"
                   r"диск[иа]|шин[аы]|колеса|резина|коврик\w*|чехл\w*|магнитол\w*|запчаст\w*|турбин\w*|редуктор|подвеск\w*|глушитель|зеркал[оа]|салон)\b")

# Очевидные заглушки — всегда; «круглые» маленькие цены — только если рядом такие же стоят в разы дороже
_FAKE_PRICES = {1, 2, 3, 10, 11, 12, 111, 123, 321, 1111, 1234, 11111, 12345, 54321, 111111, 123456, 654321, 1111111, 1234567,
                9999999, 11111111, 12345678, 99999999, 111111111, 123456789, 999999999}
_ROUND_PRICES = {50, 90, 99, 100, 500, 777, 999, 1000, 5000, 7777, 9999, 10000, 77777, 99999, 100000, 777777, 999999, 1000000}


def fake_price(price: int | None, median: int | None = None) -> bool:
    if price is None or price in _FAKE_PRICES:
        return True
    if median and price in _ROUND_PRICES:
        return price * 5 < median or price > median * 8
    return price < 50 and not (median and median < 500)


def is_accessory(title: str, query: str) -> bool:
    """«Чехол для iPhone 13» — аксессуар; «iPhone 13 + чехол в подарок» — сам товар."""
    q = norm(query)
    if ACCESSORY_RE.search(q) or BROKEN_RE.search(q):
        return False                       # человек сам ищет чехол/запчасть
    t = norm(title)
    if affirmed(BROKEN_RE, t):
        return True
    m = ACCESSORY_RE.search(t)
    if not m:
        return False
    first = first_hit(query_tokens(query), t)
    return first < 0 or m.start() < first


_HOME_RE = re.compile(r"\b(?:квартир|апартамент|комнат|дом\b|дач[аи]\b|коттедж|таунхаус|гараж|участок)[^\n]*\d\s*(?:м²|м2|сот)", re.I)


def is_home(title: str) -> bool:
    """Жильё: названия Авито пишет сам — «2-к. квартира, 58 м², 5/9 эт.», «Дом 120 м² на участке 6 сот.»."""
    return bool(_HOME_RE.search(title or ""))


def subject(l: Listing) -> str:
    """Где искать слова запроса: в названии и параметрах, а у жилья ещё в адресе и описании — район в название не попадает."""
    text = f"{l.title} {l.specs}"
    if not is_home(l.title):
        return text
    if "апартамент" in l.title.lower():
        text += " квартира"
    return text + " " + re.sub(r"\d", " ", f"{l.address} {l.description}")


def relevance_miss(title: str, tokens: list[str]) -> list[str]:
    """Каких слов запроса нет в названии."""
    return missing_tokens(title, tokens)


def off_topic(title: str, query: str) -> bool:
    tokens = query_tokens(query)
    miss = relevance_miss(title, tokens)
    # допускаем одно пропущенное «уточняющее» слово в длинном запросе, но не цифры (модель/объём) и не версию (Pro/Max)
    if not miss:
        return False
    return len(miss) > (1 if len(tokens) >= 4 else 0) or any(m.isdigit() for m in miss) or bool(variants_in(" ".join(miss)))


def other_variant(title: str, query: str) -> bool:
    """Искали «iphone 13», а это «iPhone 13 Pro»."""
    if not re.search(r"\d", query):
        return False
    t = re.sub(r"(?<=\d)\+(?=[\s,.)]|$)", " plus ", norm(title)).replace(" + ", " ")
    return bool(variants_in(t) - variants_in(query))


def evidence(text: str, strong: list[re.Pattern], weak: list[re.Pattern], private: bool) -> bool:
    """Достаточно ли улик, что это магазин/салон. Если площадка пишет «Частное лицо» — планка выше."""
    score = 2 * count_affirmed(strong, text, past=True)
    if score < 4:
        score += count_affirmed(weak, text, past=True)
    return score >= (3 if private else 2)


# --------------------------------------------------------------- проверка

@dataclass
class JunkContext:
    site: str = "avito"
    query: str = ""                       # текст запроса (Авито) или модель (Дром)
    is_auto: bool = False                 # отслеживание автомобилей на Авито
    median: int | None = None             # рыночная цена ТАКИХ ЖЕ объявлений (см. market.py)
    seen: dict[str, list[tuple[str, str]]] = field(default_factory=dict)      # отпечаток → чьи такие объявления уже были
    elsewhere: set[str] = field(default_factory=set)     # ID, уже присланные в других отслеживаниях пользователя
    rent_ok: bool = False                 # отслеживание аренды («Квартиры → Снять»)

    def remember(self, l: Listing) -> None:
        self.seen.setdefault(fingerprint(l), []).append((l.seller_id, l.description))

    def reposted(self, l: Listing) -> bool:
        """Похожее уже было. Но «iPhone 13, 128 ГБ» за 45 000 продают десятки людей: смотрим, тот же ли это продавец."""
        return any(_same_author(l, seller, text) for seller, text in self.seen.get(fingerprint(l), ()))


def fingerprint(l: Listing) -> str:
    """Отпечаток объявления — одинаков у перевыложенного объявления с новым ID."""
    title = re.sub(r"[^a-zа-я0-9]+", "", l.title.lower().replace("ё", "е"))
    specs = re.sub(r"[^a-zа-я0-9]+", "", (l.specs or "").lower())[:60]
    addr = re.sub(r"[^a-zа-я0-9]+", "", (l.address or "").lower())[:40]
    return f"{l.site}|{title[:80]}|{l.price or 0}|{specs}|{addr}"[:250]


def _same_author(l: Listing, seller: str, text: str) -> bool:
    a, b = (re.sub(r"[^a-zа-я0-9]+", "", t.lower()) for t in (l.description, text))
    size = min(len(a), len(b))                       # в карточке начало описания, на странице — всё: сравниваем общее начало
    alike = a[:size] == b[:size]
    if l.seller_id and seller:
        return l.seller_id == seller or (alike and size >= 80)       # длинный текст слово в слово — второй профиль того же продавца
    return alike or size < 20


COMPANY_LABELS = ("компания", "магазин", "дилер", "автосалон", "агентство", "официальный дилер")
PRIVATE_LABELS = ("частное лицо", "собственник", "частник")


def junk_rule(l: Listing, rules: set[str], ctx: JunkContext) -> str:
    """Ключ сработавшего правила или пустая строка, если объявление нормальное."""
    if not rules:
        return ""
    title = l.title or ""
    body = f"{l.specs}\n{l.description}"
    blob = f"{title}\n{body}\n{l.seller}"
    q = (ctx.query or "").lower()
    car = ctx.site == "drom" or ctx.is_auto

    if "dupe" in rules and l.item_id in ctx.elsewhere:
        return "dupe"
    if "repost" in rules and ctx.reposted(l):
        return "repost"
    if "wanted" in rules and WANTED_RE.search(title) and not WANTED_RE.search(q):
        return "wanted"
    if "scam" in rules and (affirmed(SCAM_RE, blob) or (ctx.site != "drom" and affirmed(MESSENGER_RE, blob))):
        return "scam"
    if "rent" in rules and not ctx.rent_ok and RENT_RE.search(title) and not RENT_RE.search(q):
        return "rent"
    if "swap" in rules and affirmed(SWAP_RE, f"{title}\n{l.description}") and not SWAP_RE.search(q):
        return "swap"
    if "accessory" in rules:
        if q and is_accessory(title, q):
            return "accessory"
        if car and re.match(_CAR_PARTS_RE, norm(title)) and not _CAR_PARTS_RE.search(norm(q)):
            return "accessory"
    if "noprice" in rules and fake_price(l.price, ctx.median):
        return "noprice"
    if "copy" in rules and not COPY_RE.search(q) and affirmed(COPY_RE, blob):
        return "copy"
    if not car:
        if "locked" in rules and not LOCKED_RE.search(q) and affirmed(LOCKED_RE, blob):
            return "locked"
        if "broken" in rules and not is_home(title) and not BROKEN_RE.search(q) and affirmed(BROKEN_RE, blob):
            return "broken"
    if "relevance" in rules and q and off_topic(subject(l), q):
        return "relevance"
    if "variant" in rules and q and other_variant(title, q):
        return "variant"
    label = l.seller_type.lower().strip()
    is_company = label.startswith(COMPANY_LABELS)
    private = label.startswith(PRIVATE_LABELS)
    if "shops" in rules and not car and (is_company or evidence(blob, SHOP_STRONG, SHOP_WEAK, private)):
        return "shops"
    if "dealers" in rules and car and (is_company or evidence(blob, DEALER_STRONG, DEALER_WEAK, private)):
        return "dealers"
    if car:
        full = f"{blob}\n" + "\n".join(f"{k}: {v}" for k, v in l.params.items())
        if "docs" in rules and affirmed(DOCS_RE, full):
            return "docs"
        if "damaged" in rules and is_damaged(full):
            return "damaged"
        if "auction" in rules and affirmed(AUCTION_RE, f"{title}\n{body}", past=True):
            return "auction"
        if "rhd" in rules and affirmed(RHD_RE, full):
            return "rhd"
    if "cheap" in rules and ctx.median and l.price and l.price * 2.5 < ctx.median:
        return "cheap"
    if "nophoto" in rules and not l.image_url:
        return "nophoto"
    return ""


def junk_reason(l: Listing, rules: set[str], ctx: JunkContext) -> str:
    """Причина отсева (по-русски) или пустая строка, если объявление нормальное."""
    key = junk_rule(l, rules, ctx)
    return RULES[key].reason if key else ""
