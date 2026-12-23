"""Экономия памяти: на бесплатном тарифе хостинга её 256 МБ, и без этого бот занимал бы почти всё сразу после запуска.

aiogram при импорте собирает схемы проверки для всех шестисот с лишним типов Telegram — это больше ста мегабайт, а боту
нужны десятка три. Здесь сборка откладывается: схема появляется, когда тип впервые понадобился.

Подмена работает только на время импорта aiogram и только для его собственных классов. Если после импорта хоть что-то
пошло не так (другая версия библиотеки), всё собирается обычным способом — просто памяти уйдёт больше.
"""
from __future__ import annotations

import logging
import sys
from typing import Any

log = logging.getLogger(__name__)
_names: dict[str, Any] = {}


def _ours(cls: type) -> bool:
    return cls.__module__.startswith("aiogram.")


def install() -> None:
    """Вызывается до первого импорта aiogram. Уже импортирован — значит, экономить поздно."""
    if "aiogram.types" in sys.modules:
        return
    from pydantic import BaseModel
    original = BaseModel.__dict__["model_rebuild"].__func__

    def postponed(cls, **kwargs):
        return None if _ours(cls) else original(cls, **kwargs)

    def on_demand(cls, **kwargs):
        if _ours(cls) and kwargs.get("_types_namespace") is None:
            kwargs["_types_namespace"] = _names
        return original(cls, **kwargs)

    BaseModel.model_rebuild = classmethod(postponed)
    try:
        import aiogram.types as types
    finally:
        BaseModel.model_rebuild = classmethod(on_demand)
    try:
        _collect(types)
        _check(types)
    except Exception as exc:
        log.warning("Экономия памяти не включилась (%s: %s) — собираю все типы сразу", type(exc).__name__, exc)
        for name in types.__all__:
            entity = getattr(types, name)
            if hasattr(entity, "model_rebuild"):
                entity.model_rebuild(force=True)


def _collect(types) -> None:
    """Имена, на которые типы ссылаются друг на друга, — те же, что использует сам aiogram."""
    from typing import Literal, Optional, Union

    from aiogram.client.default import Default
    _names.update({"List": list, "Optional": Optional, "Union": Union, "Literal": Literal, "Default": Default},
                  **{name: getattr(types, name) for name in types.__all__})


def _check(types) -> None:
    who = {"id": 1, "is_bot": False, "first_name": "я"}
    update = types.Update.model_validate({"update_id": 1, "message": {
        "message_id": 1, "date": 1, "text": "ок", "chat": {"id": 1, "type": "private"}, "from": who}})
    if update.message is None or update.message.text != "ок":
        raise RuntimeError("тип Update собрался неверно")
