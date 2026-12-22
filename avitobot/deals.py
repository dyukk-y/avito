"""Этапы сделки: от «присматриваюсь» до «купил». Общие для чата и приложения."""
from __future__ import annotations

from datetime import datetime, timedelta

STAGES: dict[str, tuple[str, str]] = {          # ключ → (значок, название)
    "watch": ("👀", "Присматриваюсь"),
    "wrote": ("✉️", "Написал"),
    "meet": ("🤝", "Договорились"),
    "bought": ("✅", "Купил"),
    "no": ("✖️", "Не подошло"),
}
ACTIVE = ("watch", "wrote", "meet")

REMINDERS: dict[str, str] = {"1h": "через час", "eve": "сегодня вечером", "tom": "завтра утром", "3d": "через 3 дня"}


def stage_label(stage: str | None) -> str:
    icon, title = STAGES.get(stage or "watch", STAGES["watch"])
    return f"{icon} {title}"


def remind_at(when: str, now: datetime) -> datetime:
    """Местное время напоминания. «Сегодня вечером» поздним вечером — это уже завтрашний вечер."""
    if when == "1h":
        return now + timedelta(hours=1)
    if when == "3d":
        return (now + timedelta(days=3)).replace(hour=10, minute=0, second=0, microsecond=0)
    if when == "tom":
        return (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    evening = now.replace(hour=19, minute=0, second=0, microsecond=0)
    return evening if evening > now else evening + timedelta(days=1)
