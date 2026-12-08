"""Заготовленные вопросы продавцу.

Вопросы подбираются под категорию и под то, о чём продавец НЕ написал:
не указано состояние — спросим про состояние; про iCloud ни слова — спросим про iCloud и т.д.
Список для объявления детерминирован, поэтому выбранные вопросы можно хранить битовой маской
прямо в callback-данных кнопок — без памяти на сервере, всё переживает перезапуск бота.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..avito.parser import Listing
from .text import Analysis

ALL = frozenset({"auto", "realty", "phones", "clothes", "home", "animals", "kids", "sport", "general"})
GOODS = ALL - {"realty", "animals"}
TECH = frozenset({"phones", "home"})


@dataclass(frozen=True)
class Question:
    key: str
    text: str                   # полный вопрос (на «вы»)
    label: str                  # подпись на кнопке
    cats: frozenset = ALL
    topics: tuple[str, ...] = ()  # если продавец уже написал про ВСЕ эти темы — вопрос не нужен
    priority: int = 50            # чем выше, тем раньше в списке
    needs_price: bool = False


BANK: list[Question] = [
    # --- всегда полезные
    Question("actual", "Объявление ещё актуально?", "Актуально?", priority=100),
    Question("view", "Можно ли посмотреть вживую перед покупкой?", "Можно посмотреть?", GOODS | {"animals"},
             priority=90),
    Question("view_flat", "Когда можно посмотреть квартиру?", "Когда показ?", frozenset({"realty"}), priority=95),
    Question("when", "Когда вам удобно показать — сегодня вечером или завтра?", "Когда удобно?", ALL - {"realty"},
             priority=80, topics=("time",)),
    Question("where", "Где можно посмотреть? Подскажите, пожалуйста, адрес или ближайшее метро.", "Где посмотреть?",
             topics=("location",), priority=60),
    Question("condition", "В каком состоянии товар? Есть ли царапины, сколы или другие дефекты?", "Состояние?",
             GOODS - {"auto"}, topics=("condition",), priority=88),
    Question("defects", "Есть ли какие-то дефекты или нюансы, о которых стоит знать заранее?", "Дефекты/нюансы?",
             GOODS, topics=("defects",), priority=70),
    Question("working", "Всё исправно работает, без нареканий?", "Всё работает?", TECH,
             topics=("working",), priority=72),
    Question("check", "Можно будет проверить работу на месте при покупке?", "Проверить на месте?", TECH,
             topics=("viewing",), priority=55),
    Question("photos", "Можете прислать ещё пару фото — крупным планом и при дневном свете?", "Ещё фото?",
             priority=35),
    Question("reason", "Подскажите, почему продаёте?", "Почему продаёте?", GOODS, topics=("reason",), priority=40),
    Question("kit", "Что входит в комплект?", "Комплект?", TECH | {"kids", "sport", "general"},
             topics=("kit",), priority=58),
    Question("docs", "Сохранились ли чек, гарантия или коробка?", "Чек/гарантия?", TECH | {"clothes", "general"},
             topics=("documents",), priority=45),
    Question("bargain", "Возможен ли небольшой торг?", "Торг возможен?", topics=("bargain",), priority=52),
    Question("offer", "Готов(а) забрать сегодня за {offer} ₽ — договоримся?", "Предложить {offer_short}",
             GOODS | {"animals"}, topics=("bargain",), priority=50, needs_price=True),
    Question("delivery", "Возможна ли отправка Авито Доставкой?", "Есть доставка?",
             GOODS - {"auto"}, topics=("delivery",), priority=48),
    Question("hold", "Можете придержать до завтра? Очень интересует.", "Придержать?", GOODS | {"animals"},
             priority=30),
    Question("today", "Могу подъехать сегодня — во сколько вам удобно?", "Подъехать сегодня?",
             GOODS | {"animals"}, priority=42),
    # --- электроника
    Question("battery", "Какая ёмкость аккумулятора (процент в настройках)?", "Ёмкость АКБ?",
             frozenset({"phones"}), topics=("battery",), priority=78),
    Question("repair", "Устройство ремонтировалось? Менялись ли экран, аккумулятор или другие детали?",
             "Был ремонт?", frozenset({"phones"}), topics=("repair",), priority=76),
    Question("lock", "Устройство отвязано от iCloud / Google-аккаунта и сброшено до заводских настроек?",
             "Отвязан от аккаунта?", frozenset({"phones"}), topics=("lock",), priority=74),
    Question("original_tech", "Это оригинал? Ростест или привезён из-за границы?", "Оригинал/Ростест?",
             frozenset({"phones"}), topics=("original",), priority=60),
    Question("memory", "Сколько встроенной памяти?", "Сколько памяти?", frozenset({"phones"}),
             topics=("memory",), priority=56),
    # --- авто
    Question("tech_state", "Какое техническое состояние? Есть ли вложения по двигателю, коробке или ходовой?",
             "Техсостояние?", frozenset({"auto"}), topics=("condition",), priority=84),
    Question("pts", "ПТС оригинал или дубликат? Сколько владельцев по ПТС?", "ПТС/владельцы?",
             frozenset({"auto"}), topics=("pts", "owners"), priority=86),
    Question("accidents", "Были ли ДТП? Есть ли окрашенные или заменённые детали?", "ДТП/окрасы?",
             frozenset({"auto"}), topics=("accidents",), priority=85),
    Question("mileage", "Пробег реальный? Есть ли сервисная история обслуживания?", "Пробег/история?",
             frozenset({"auto"}), topics=("mileage", "service"), priority=80),
    Question("legal", "Машина не в залоге, нет ограничений на регистрационные действия?", "Залог/ограничения?",
             frozenset({"auto"}), topics=("legal",), priority=75),
    Question("vin", "Пришлите, пожалуйста, VIN — хочу проверить историю.", "Прислать VIN?",
             frozenset({"auto"}), topics=("vin",), priority=70),
    Question("diag", "Можно ли перед покупкой заехать на диагностику и проверить толщиномером?",
             "Диагностика?", frozenset({"auto"}), priority=65),
    # --- недвижимость
    Question("owner", "Вы собственник или агент? Есть ли комиссия?", "Собственник? Комиссия?",
             frozenset({"realty"}), topics=("owner_or_agent", "commission"), priority=90),
    Question("deposit", "Какой залог и как оплачиваются коммунальные услуги?", "Залог и КУ?",
             frozenset({"realty"}), topics=("deposit", "utilities"), priority=85),
    Question("pets", "Можно ли заселиться с домашним животным?", "Можно с животными?",
             frozenset({"realty"}), topics=("pets",), priority=60),
    Question("kids_ok", "Можно ли с ребёнком?", "Можно с детьми?", frozenset({"realty"}),
             topics=("kids_ok",), priority=55),
    Question("term", "На какой срок сдаёте и заключаете ли договор?", "Срок и договор?",
             frozenset({"realty"}), topics=("term",), priority=70),
    Question("move_in", "С какого числа можно заехать?", "Когда заезд?", frozenset({"realty"}), priority=66),
    # --- одежда
    Question("measure", "Подскажите точные замеры (длина, ширина/длина стельки)?", "Замеры?",
             frozenset({"clothes"}), topics=("size",), priority=82),
    Question("fit", "Размер соответствует или маломерит?", "Маломерит?", frozenset({"clothes"}), priority=60),
    Question("original", "Это оригинал? Где покупали, есть ли чек или бирки?", "Оригинал?",
             frozenset({"clothes"}), topics=("original",), priority=70),
    # --- для дома
    Question("dims", "Какие точные габариты (ширина × глубина × высота)?", "Габариты?", frozenset({"home"}),
             topics=("dimensions",), priority=66),
    Question("pickup", "Какой этаж, есть ли лифт? Нужно ли разбирать для вывоза?", "Этаж/вывоз?",
             frozenset({"home"}), topics=("pickup",), priority=50),
    Question("smell", "В доме нет курящих и животных? Нет ли запаха?", "Без запахов?",
             frozenset({"home"}), topics=("smell",), priority=40),
    # --- животные
    Question("age", "Сколько сейчас малышу?", "Возраст?", frozenset({"animals"}), topics=("age",), priority=85),
    Question("vaccines", "Сделаны ли прививки, есть ли ветпаспорт?", "Прививки?", frozenset({"animals"}),
             topics=("vaccines",), priority=84),
    Question("pet_docs", "Есть ли документы или родословная?", "Документы?", frozenset({"animals"}),
             topics=("pet_docs",), priority=60),
    Question("litter", "Приучен к лотку или пелёнке?", "Приучен?", frozenset({"animals"}),
             topics=("litter",), priority=55),
    Question("parents", "Можно ли посмотреть родителей?", "Родители?", frozenset({"animals"}), priority=50),
    # --- спорт / детское
    Question("height", "На какой рост подойдёт?", "На какой рост?", frozenset({"sport", "kids"}),
             topics=("size",), priority=60),
]

BANK_BY_KEY = {q.key: q for q in BANK}
MAX_QUESTIONS = 18     # влезает в клавиатуру и в 18-битную маску
DEFAULT_PRESELECT = 2  # сколько вопросов о том, что продавец не указал, отметить сразу
VIEWING_KEYS = ("view", "view_flat", "when")  # «можно посмотреть?» и «когда?» — отмечены всегда


def nice_offer(price: int, discount: float = 0.1) -> int:
    """Цена для торга: −10% с округлением вниз до «красивого» числа."""
    raw = price * (1 - discount)
    if price < 1_000:
        step = 50
    elif price < 10_000:
        step = 100
    elif price < 100_000:
        step = 500
    elif price < 1_000_000:
        step = 1_000
    else:
        step = 10_000
    return max(step, int(raw // step * step))


def fmt_price(value: int | None) -> str:
    return f"{value:,}".replace(",", " ") if value is not None else "—"


def _short_money(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".") + " млн"
    if value >= 10_000:
        return f"{value // 1000} тыс"
    return fmt_price(value)


@dataclass(frozen=True)
class Prepared:
    key: str
    text: str
    label: str


def build_questions(listing: Listing, analysis: Analysis, custom: list[tuple[int, str]] | None = None
                    ) -> tuple[list[Prepared], int]:
    """Список вопросов для объявления и маска предвыбранных.

    custom — пользовательские шаблоны [(id, текст)].
    """
    offer = nice_offer(listing.price) if listing.price and listing.price >= 300 else None
    ranked: list[tuple[int, Question]] = []
    for q in BANK:
        if analysis.category not in q.cats:
            continue
        if q.needs_price and not offer:
            continue
        covered = bool(q.topics) and all(analysis.says(t) for t in q.topics)
        # Про «без торга» не торгуемся; остальные закрытые темы — в конец списка
        if covered and q.key in {"bargain", "offer"}:
            continue
        score = q.priority
        if covered:
            score -= 60
        elif q.topics:
            score += 15  # продавец промолчал — вопрос особенно уместен
        if q.key == "condition" and analysis.says("condition"):
            continue    # состояние указано — вместо него будет «Дефекты/нюансы?»
        if q.key == "defects" and analysis.silent("condition"):
            score -= 30  # дефекты и так спросим в вопросе про состояние
        if q.key == "photos" and (not analysis.has_photo or len(listing.description) < 40):
            score += 40
        if q.key == "view" and analysis.says("viewing"):
            score -= 20
        if q.key == "actual":
            score = 1000  # «Актуально?» всегда первым
        ranked.append((score, q))
    ranked.sort(key=lambda x: -x[0])

    prepared: list[Prepared] = []
    for _, q in ranked:
        text, label = q.text, q.label
        if q.needs_price and offer:
            text = text.format(offer=fmt_price(offer))
            label = label.format(offer_short=_short_money(offer))
        prepared.append(Prepared(q.key, text, label))
    for tpl_id, tpl_text in custom or []:
        label = tpl_text if len(tpl_text) <= 28 else tpl_text[:26].rstrip() + "…"
        prepared.insert(min(len(prepared), 6), Prepared(f"u{tpl_id}", tpl_text, "✍️ " + label))
    prepared = prepared[:MAX_QUESTIONS]

    # Предвыбор: «Актуально?», «Можно посмотреть?/Когда?» и самое важное из того, о чём продавец промолчал
    mask = 0
    for i, p in enumerate(prepared):
        if p.key == "actual" or p.key in VIEWING_KEYS:
            mask |= 1 << i
    picked = 0
    for i, p in enumerate(prepared):
        q = BANK_BY_KEY.get(p.key)
        if picked >= DEFAULT_PRESELECT:
            break
        if not q or not q.topics or p.key in {"offer", "bargain", "delivery", "where", *VIEWING_KEYS}:
            continue
        if all(analysis.says(t) for t in q.topics):
            continue
        mask |= 1 << i
        picked += 1
    return prepared, mask


def compose_message(selected: list[Prepared], listing: Listing, style: str = "full", signature: str = "") -> str:
    """Готовое сообщение продавцу из выбранных вопросов."""
    if not selected:
        return ""
    # Естественный порядок: «актуально?» → вопросы о товаре → «можно посмотреть? когда?»
    order = {"actual": -1, **{k: 100 + i for i, k in enumerate(VIEWING_KEYS)}}
    selected = sorted(selected, key=lambda p: order.get(p.key, 0))
    texts = [p.text for p in selected]
    sig = signature.strip()
    if style == "short":
        body = " ".join(texts)
        msg = f"Здравствуйте! {body}"
        return f"{msg} {sig}".strip() if sig else msg
    title = listing.title if len(listing.title) <= 50 else listing.title[:48].rstrip(" ,.") + "…"
    lines = [f"Здравствуйте! Пишу по объявлению «{title}»."]
    if len(texts) == 1:
        lines.append(texts[0])
    else:
        lines.append("")
        lines.extend(f"• {t}" for t in texts)
        lines.append("")
    lines.append("Спасибо!" + (f" {sig}" if sig else ""))
    return "\n".join(lines)


def mask_to_selected(prepared: list[Prepared], mask: int) -> list[Prepared]:
    return [p for i, p in enumerate(prepared) if mask >> i & 1]
