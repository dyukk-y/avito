"""Кто открыл приложение. Telegram подписывает данные пользователя токеном бота — подделать их без токена нельзя."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram.utils.web_app import safe_parse_webapp_init_data

from ..db import repo
from ..db.models import User
from ..runtime import Runtime

SCHEME = "tma "
MAX_AGE = timedelta(hours=24)


class Denied(Exception):
    """code: login — открыть заново из Telegram, closed — нет доступа к боту."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code, self.text = code, text


async def who(header: str, rt: Runtime) -> User:
    """Пользователь по заголовку Authorization. Приложение никого не регистрирует: доступ даёт только бот."""
    if not header.startswith(SCHEME):
        raise Denied("login", "Откройте приложение из чата с ботом")
    try:
        data = safe_parse_webapp_init_data(rt.settings.BOT_TOKEN, header[len(SCHEME):])
    except (ValueError, TypeError, KeyError):
        raise Denied("login", "Откройте приложение из чата с ботом") from None
    born = data.auth_date if data.auth_date.tzinfo else data.auth_date.replace(tzinfo=timezone.utc)
    if data.user is None or not timedelta(minutes=-5) <= datetime.now(timezone.utc) - born <= MAX_AGE:
        raise Denied("login", "Сеанс устарел — закройте приложение и откройте снова")
    uid = data.user.id
    user = await repo.get_user(uid)
    if uid in rt.banned or user is None or not (user.is_allowed or rt.is_admin(uid)):
        raise Denied("closed", "Это закрытый бот. Напишите ему /start — владелец получит заявку")
    return user
