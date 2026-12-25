"""Решение по объявлению: присылать или нет, и насколько оно хорошее. Здесь сходятся все фильтры."""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from ..analysis.cars import passes_car_filters
from ..analysis.junk import RULE_BY_REASON, RULES, JunkContext, junk_rule
from ..analysis.market import Market, Sample, market_for
from ..analysis.score import Score, score_listing
from ..analysis.text import Analysis, analyze
from ..avito.parser import Listing, parse_age
from ..config import Settings
from ..db import repo
from ..db.models import Item, Search, User
from ..prefs import is_muted, search_is_auto, search_query, search_rules, search_spec, site_prefs
from .filters import parse_words, passes

JUNK_MARK = "🧹"
NO_WORDS = "нет нужных слов"
MARKET_REASONS = ("не дешевле рынка", "не с чем сравнить цену", "оценка ниже")      # зависит и от чужих цен, не только от фильтров
PRICE_REASONS = ("цена выше", "не дешевле рынка", "оценка ниже")      # отсев, который снимается снижением цены
_RENT_PATH = ("sdam", "snyat", "posutochno", "arenda", "na_dlitelnyy_srok")
_HOME_PATH = ("/kvartiry", "/komnaty", "/doma_dachi_kottedzhi", "/kommercheskaya_nedvizhimost", "/garazhi_i_mashinomesta")


def _for_rent(search: Search) -> bool:
    """Ищут аренду: так сказано в ссылке или жильё нужно по цене, за которую его не купить."""
    url = (search.url or "").lower()
    return any(x in url for x in _RENT_PATH) or bool(any(x in url for x in _HOME_PATH) and search.max_price and search.max_price <= 300_000)


@dataclass
class Verdict:
    reason: str = ""                 # пусто — присылать
    rule: str = ""                   # ключ правила фильтра шлака, если сработало оно
    score: Score | None = None
    market: Market | None = None
    analysis: Analysis | None = None

    @property
    def ok(self) -> bool:
        return not self.reason


@dataclass
class Judge:
    """Все фильтры одного отслеживания, собранные один раз на проверку."""
    search: Search
    user: User
    prefs: dict
    rules: set[str]
    include: list[str]
    exclude: list[str]
    car: dict
    is_auto: bool
    now: datetime                                  # местное время — для возраста объявлений
    hidden: set[str] = field(default_factory=set)
    sellers: set[str] = field(default_factory=set)
    samples: list[Sample] = field(default_factory=list)
    ctx: JunkContext = field(default_factory=JunkContext)
    ids: list[str] = field(default_factory=list)   # объявления, о которых судим
    changed: bool = False                          # настройки поменяли уже после начала проверки

    @classmethod
    async def build(cls, search: Search, user: User, settings: Settings, ids: list[str] | None = None) -> Judge:
        site = search.site or "avito"
        is_auto = search_is_auto(search)
        return cls(
            **await cls._wishes(search, user, settings, ids or []), is_auto=is_auto, ids=ids or [],
            now=datetime.now(settings.tz).replace(tzinfo=None),
            samples=await repo.market_samples(search.id),
            ctx=JunkContext(site=site, query=search_query(search), is_auto=is_auto,
                            rent_ok=_for_rent(search)))

    @staticmethod
    async def _wishes(search: Search, user: User, settings: Settings, ids: list[str]) -> dict:
        """То, что человек может поменять в любую минуту."""
        prefs = site_prefs(user, search.site or "avito", settings)
        exclude = parse_words(search.exclude_words)
        exclude += [w for w in parse_words(prefs["stop"]) if w not in exclude]
        return dict(search=search, user=user, prefs=prefs, rules=search_rules(search, user, settings),
                    include=parse_words(search.include_words), exclude=exclude, car=_json(search.car_filters),
                    hidden=await repo.hidden_ids(user.id, ids), sellers={b.seller_id for b in await repo.blocked_sellers(user.id)})

    def _filters(self) -> tuple:
        s = self.search
        return (self.prefs, self.rules, self.include, self.exclude, self.car, self.hidden, self.sellers,
                s.min_price, s.max_price, s.below_market, s.min_score)

    async def refresh(self, search: Search, user: User, settings: Settings) -> None:
        """Проверка идёт минутами. Новое стоп-слово или скрытый продавец действуют сразу, а не со следующей."""
        before = self._filters()
        for name, value in (await self._wishes(search, user, settings, self.ids)).items():
            setattr(self, name, value)
        self.changed = self.changed or self._filters() != before

    def again(self, l: Listing, v: Verdict) -> Verdict:
        """Решение, принятое до того, как настройки поменяли, — заново."""
        return self.judge(l, repeat=True) if v.ok and self.changed else v

    @property
    def defer_words(self) -> bool:
        """В карточках Дрома нет описания: нужные слова ищем, когда откроем само объявление."""
        return (self.search.site == "drom" and bool(self.include) and bool(self.prefs["deep"])
                and not search_spec(self.search).get("fallback_model"))

    def learn_prices(self, listings: list[Listing]) -> None:
        """Добавляет к рынку цены новых объявлений — кроме явного шлака."""
        text_rules = self.rules - {"cheap", "repost", "dupe", "nophoto"}
        known = {s.item_id for s in self.samples}
        for l in listings:
            if l.price and l.item_id not in known and not junk_rule(l, text_rules, replace(self.ctx, median=None)):
                self.samples.append(Sample(l.title, l.price, l.item_id))

    def market(self, l: Listing) -> Market | None:
        return market_for(l.title, self.samples, self.is_auto, l.item_id)

    def look(self, l: Listing, market: Market | None = None) -> Verdict:
        """Оценка без фильтрации — для карточки и рейтинга."""
        market = market or self.market(l)
        a = analyze(l, self.search.url or l.url, market.stats.median if market and market.similar else None)
        score = score_listing(l, a, market, parse_age(l.date_text, self.now), self.now.year)
        return Verdict(score=score, market=market, analysis=a)

    def muted(self, l: Listing, v: Verdict) -> bool:
        """Прислать без звука? «Звук у выгодных» — ради заметно дешёвых и лучших, если к ним нет вопросов."""
        good = False
        if not (v.analysis and v.analysis.flags):
            cheap = bool(l.price and v.market and v.market.similar and l.price <= v.market.stats.median * 0.9)
            good = cheap or bool(v.score and v.score.value >= 80)
        s, p = self.search, self.prefs
        return is_muted(s.silent, s.loud_good, good) or is_muted(p["silent"], p["loud_good"], good)

    def judge(self, l: Listing, repeat: bool = False, check_words: bool = True, check_age: bool = True) -> Verdict:
        """repeat=True — объявление уже знакомо (второй взгляд, снижение цены): повторы не проверяем."""
        v = self.look(l)
        s = self.search
        if l.item_id in self.hidden:
            v.reason = "скрыто"
            return v
        if l.seller_id and l.seller_id in self.sellers:
            v.reason = "продавец в вашем чёрном списке"
            return v
        ok, why = passes(l, s.min_price, s.max_price, self.include if check_words else [], self.exclude)
        if ok:
            ok, why = passes_car_filters(l, self.car)
        if not ok:
            v.reason = why
            return v
        age = parse_age(l.date_text, self.now)
        if check_age and age is not None and age > timedelta(hours=int(self.prefs["max_age"])):
            v.reason = "старое (поднятое/VIP)"
            return v
        self.ctx.median = v.market.stats.median if v.market else None
        v.rule = junk_rule(l, self.rules - {"repost", "dupe"} if repeat else self.rules, self.ctx)
        if v.rule:
            v.reason = f"{JUNK_MARK} {RULES[v.rule].reason}"
            return v
        if s.below_market and l.price:
            if v.market:
                diff, _ = v.market.stats.verdict(l.price)
                if diff is None or diff > -s.below_market:
                    v.reason = "не дешевле рынка"
                    return v
            elif len(self.samples) >= 20:      # цен уже много, но похожих нет — утверждать «дешевле рынка» нельзя
                v.reason = "не с чем сравнить цену"
                return v
        if s.min_score and v.score and v.score.value < s.min_score:
            v.reason = f"оценка ниже {s.min_score}"
        elif l.reserved:                              # последним: в остальном подходит — освободится, пришлём
            v.reason = repo.RESERVED
        return v

    def recheck(self, item: Item, card: Listing | None = None) -> Verdict:
        """Знакомое объявление — по нынешним фильтрам. card — свежая карточка из выдачи (с новой ценой).

        Если объявление уже открывали, судим по полному тексту. Старая пометка 🧹 не приговор: правило могли выключить.
        А вот «перевыложенное» и «уже присылал» по самому объявлению не увидеть — верим пометке, пока правило включено.
        """
        stored = repo.item_to_listing(item)
        l = stored if card is None else (merge_full(card, stored) if item.is_full else None) or card
        v = self.judge(l, repeat=True, check_words=item.is_full or not self.defer_words, check_age=False)
        freed = card is not None and card.reserved is False
        if v.ok and (item.skip_reason == repo.GONE or (item.skip_reason == repo.RESERVED and not freed)):
            v.reason = item.skip_reason
        if not v.ok and item.skip_reason == repo.RESTORED and item.item_id not in self.hidden:
            v.rule = v.reason = ""               # человек сам вернул именно это объявление — фильтры его больше не трогают
        rule = RULE_BY_REASON.get(item.skip_reason.removeprefix(JUNK_MARK).strip(), "")
        if v.ok and rule in {"repost", "dupe"} and rule in self.rules:
            v.rule, v.reason = rule, item.skip_reason
        return v


def merge_full(card: Listing, full: Listing | None) -> Listing | None:
    """Карточка из выдачи + страница объявления. None — страница пустая, доверять ей нельзя."""
    if full is None or not (full.description or full.params):
        return None
    return replace(card, price=card.price or full.price, description=full.description or card.description,
                   address=card.address or full.address, date_text=card.date_text or full.date_text,
                   image_url=card.image_url or full.image_url, seller=full.seller or card.seller,
                   seller_type=full.seller_type or card.seller_type, seller_rating=full.seller_rating or card.seller_rating,
                   seller_id=full.seller_id or card.seller_id, params=full.params, specs=card.specs or full.specs,
                   images=full.images, closed=full.closed, is_full=True, views=full.views, views_today=full.views_today,
                   seller_since=full.seller_since, seller_reply=full.seller_reply,
                   reserved=card.reserved if full.reserved is None else full.reserved)


def _json(raw: str | None) -> dict:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
