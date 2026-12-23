"""🤝 Торг: с какой цены начать, на чём сойтись и чем это объяснить продавцу.

Доводы — только те, что правда видны боту: цены похожих, срок продажи, прошлые снижения. Ничего не выдумываем.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..avito.parser import Listing
from .facts import times
from .lang import affirmed, rx
from .market import Market
from .questions import fmt_price, nice_offer

NO_BARGAIN = rx(r"\bбез\s+торг",
                r"\bторг\w*\s+(?:не\s*уместен|нет|не\s+будет|исключ)", r"\bцена\s+(?:окончательн|фиксирован)", r"\bне\s+торгу")
BARGAIN = rx(r"\bторг\b", r"\bторгу\w*", r"\bуступл?ю", r"\bуступк", r"\bскидк")


@dataclass
class Bargain:
    offer: int                       # с какой цены начать
    aim: int                         # на чём хорошо сойтись
    percent: int                     # насколько offer ниже цены
    chance: str                      # «высокий» | «средний» | «низкий»
    reasons: list[str] = field(default_factory=list)       # почему столько — для покупателя
    message: str = ""


def bargain(l: Listing, market: Market | None = None, days: int | None = None, first_price: int | None = None,
            signature: str = "") -> Bargain | None:
    """days — сколько дней объявление висит (сколько его видит бот); first_price — цена, когда увидели впервые."""
    if not l.price or l.price < 300:
        return None
    text = l.text_blob
    pct, why, args = 7.0, [], []
    closed = bool(NO_BARGAIN.search(text))
    if closed:
        pct = 2
        why.append("продавец пишет «без торга» — просите немного и только после осмотра")
    elif affirmed(BARGAIN, text):
        pct += 3
        why.append("продавец сам пишет, что торг возможен")
    if market:
        diff = round((l.price - market.stats.median) / market.stats.median * 100)
        what = "похожие" if market.similar else "объявления в этой выдаче"
        if diff >= 5:
            if not closed:
                pct += min(10, diff * 0.6)
            why.append(f"{what} стоят около {fmt_price(market.stats.median)} ₽ — здесь дороже на {diff}%")
            if market.similar:
                args.append(f"Похожие сейчас продают примерно за {fmt_price(market.stats.median)} ₽.")
        elif diff <= -15:
            pct = min(pct, 3)
            why.append(f"цена уже на {-diff}% ниже похожих — торгуйтесь мягко, иначе заберут другие")
    if days is not None and days >= 14:
        if not closed:
            pct += 5 if days >= 30 else 3
        why.append(f"объявление висит уже {days} {_days(days)}")
    if l.views is not None and l.views_days and l.views_days >= 7 and l.views < 10 * l.views_days:
        if not closed:
            pct += 2
        why.append(f"смотрят редко: {l.views} {times(l.views)} за {l.views_days} {_days(l.views_days)}")
    if first_price and l.price < first_price:
        drop = round((first_price - l.price) / first_price * 100)
        if drop >= 3 and not closed:
            pct += 2
        if drop:
            why.append(f"цену уже снижали на {drop}% — продавец готов двигаться")
    if l.seller_type.lower().startswith(("компания", "магазин", "дилер", "автосалон")):
        pct = max(2.0, pct - 3)
        why.append("продаёт компания — обычно уступают меньше")
    if l.views_today and l.views_today >= 100:
        pct = min(pct, 5)
        why.append(f"сегодня смотрели уже {l.views_today} {times(l.views_today)} — спрос большой, долго не торгуйтесь")
    if not why:
        why.append("особых поводов для скидки не видно — просите обычные 5–7%")
    pct = max(2.0, min(20.0, pct))
    offer = nice_offer(l.price, pct / 100)
    aim = max(offer, nice_offer(l.price, pct / 200))
    real = round((l.price - offer) / l.price * 100)
    chance = "низкий" if closed or pct <= 3 else ("высокий" if pct >= 12 else "средний")
    sign = f" {signature.strip()}" if signature.strip() else ""
    parts = ["Здравствуйте! Объявление ещё актуально?", *args,
             f"Могу забрать сегодня за {fmt_price(offer)} ₽, если всё в порядке при осмотре. Договоримся?"]
    return Bargain(offer, aim, real, chance, why, " ".join(parts) + sign)


def _days(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    return "дня" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "дней"
