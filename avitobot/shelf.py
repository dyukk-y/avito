"""Витрина: объявления пользователя, оценённые по его нынешним фильтрам. Отсюда берут данные лента приложения и главный экран.

Оценка сотен объявлений — это заметная работа процессора, поэтому она идёт в отдельном потоке, а готовое хранится,
пока не прошла новая проверка и не поменялись фильтры.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime

from .config import Settings
from .db import repo
from .db.models import Item, Search, User
from .monitor.judge import Judge

LIMIT = 250                 # сколько последних объявлений отслеживания держать в ленте
MEMO = 30 * 60              # секунд: столько оценка объявления живёт без пересчёта — рынок так быстро не меняется


@dataclass(slots=True)
class Card:
    pk: int
    item_id: str
    search_id: int
    site: str
    title: str
    url: str
    price: int | None
    first_price: int | None
    image: str | None
    address: str
    date_text: str
    specs: str
    seller_type: str
    first_seen: datetime
    last_seen: datetime
    new: bool                # прислано как новинка (а не было в выдаче при запуске)
    reason: str              # пусто — подходит; иначе почему отсеяно
    score: int
    diff: int | None         # % к медиане похожих; None — сравнить не с чем
    median: int | None
    risk: bool
    full: bool

    @property
    def ok(self) -> bool:
        return not self.reason

    @property
    def drop(self) -> int:
        """На сколько процентов подешевело с первого взгляда."""
        if not self.price or not self.first_price or self.price >= self.first_price:
            return 0
        return round((self.first_price - self.price) / self.first_price * 100)


class Shelf:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._ready: dict[int, tuple[tuple, list[Card]]] = {}
        self._memo: dict[int, tuple[tuple, float, dict[int, tuple[tuple, Card]]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._version: dict[int, int] = {}

    async def cards(self, search: Search, user: User) -> list[Card]:
        filters = (search.url, search.min_price, search.max_price, search.include_words, search.exclude_words, search.car_filters,
                   search.below_market, search.min_score, search.junk, search.spec, user.site_prefs, await repo.taste_mark(user.id))
        key = (self._version.get(search.id, 0), search.last_check_at, filters)
        async with self._locks.setdefault(search.id, asyncio.Lock()):
            ready = self._ready.get(search.id)
            if ready and ready[0] == key:
                return ready[1]
            items = await repo.recent_items(search.id, LIMIT)
            memo_key, born, memo = self._memo.get(search.id, (None, 0.0, {}))
            if memo_key != filters or time.monotonic() - born > MEMO:
                born, memo = time.monotonic(), {}
            fresh = [i for i in items if i.id not in memo or memo[i.id][0] != _sig(i)]
            if fresh:
                judge = await Judge.build(search, user, self.settings, [i.item_id for i in fresh])
                rated = await asyncio.to_thread(_rate, judge, fresh)
                memo.update({i.id: (_sig(i), c) for i, c in zip(fresh, rated, strict=True)})
            cards = []
            for i in items:
                card = memo[i.id][1]
                card.last_seen, card.date_text = i.last_seen, i.date_text
                cards.append(card)
            self._memo[search.id] = (filters, born, memo)
            self._ready[search.id] = (key, cards)
            return cards

    async def all_cards(self, user: User, searches: list[Search]) -> list[Card]:
        """Лента по нескольким отслеживаниям: одно и то же объявление — один раз."""
        best: dict[str, Card] = {}
        for s in searches:
            for c in await self.cards(s, user):
                old = best.get(c.item_id)
                if old is None or (c.ok, c.new) > (old.ok, old.new):
                    best[c.item_id] = c
        return sorted(best.values(), key=lambda c: (c.first_seen, -c.pk), reverse=True)

    def forget(self, search_id: int) -> None:
        """Объявления изменились (проверка, открыли целиком, вернули из отсева) — пересобрать ленту; оценки остальных целы."""
        self._version[search_id] = self._version.get(search_id, 0) + 1
        self._ready.pop(search_id, None)

    def clear(self) -> None:
        """База заменена целиком (восстановление из копии)."""
        self.__init__(self.settings)


def _sig(i: Item) -> tuple:
    return i.price, i.is_full, i.skip_reason, i.notified, i.title


def _rate(judge: Judge, items: list[Item]) -> list[Card]:
    out = []
    for item in items:
        v = judge.recheck(item)
        l = repo.item_to_listing(item)
        similar = v.market is not None and v.market.similar
        diff = round((l.price - v.market.stats.median) / v.market.stats.median * 100) if similar and l.price else None
        out.append(Card(item.id, item.item_id, item.search_id, l.site, l.title, l.url, l.price, item.first_price, l.image_url,
                        l.address, l.date_text, l.specs, l.seller_type, item.first_seen, item.last_seen, item.notified, v.reason,
                        v.score.value if v.score else 0, diff, v.market.stats.median if similar else None,
                        bool(v.analysis and v.analysis.flags), item.is_full))
    return out
