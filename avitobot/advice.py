"""💡 Совет по отслеживанию: что в нём и как он хранится (searches.advice, JSON). Придумывает советы advisor.py."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .db.models import Search

REPEAT = timedelta(days=14)        # столько совет в силе, и столько же не советуем снова
# Поля отслеживания, которые совет может поменять: их запоминаем, чтобы вернуть как было
BEFORE = ("junk", "below_market", "min_score", "include_words", "exclude_words", "min_price", "max_price", "url", "spec", "name",
          "silent", "loud_good", "car_filters")


@dataclass
class Fix:
    do: str                        # rule_off, rule_on, market, score, word_off, words_clear, price, wide, sound
    v: str | int
    label: str
    effect: str = ""               # проверено на объявлениях последних дней: «пришло бы 18»; пусто — посчитать нельзя

    @property
    def text(self) -> str:
        return self.label + (f": {self.effect}" if self.effect else "")


@dataclass
class Advice:
    kind: str                      # silent | empty | noisy
    title: str
    text: str
    fixes: list[Fix] = field(default_factory=list)


def stored(s: Search) -> dict:
    try:
        data = json.loads(s.advice) if s.advice else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def current(s: Search) -> Advice | None:
    """Совет, который ещё в силе. Поменяли фильтры сами — он уже не о том."""
    d = stored(s)
    if not d.get("fixes") or d.get("off") or d.get("mark") != mark(s) or now() - d.get("at", 0) > REPEAT.total_seconds():
        return None
    return Advice(d["kind"], d["title"], d["text"], [Fix(**f) for f in d["fixes"]])


def can_undo(s: Search) -> bool:
    d = stored(s)
    return bool(d.get("undo")) and d.get("mark") == mark(s)


def now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def mark(s: Search) -> str:
    return json.dumps([getattr(s, name) for name in BEFORE if name != "name"], ensure_ascii=False)
