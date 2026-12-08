"""Регистрация пользователя и проверка доступа (для закрытого режима)."""
from __future__ import annotations

import logging
from html import escape
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, Message, TelegramObject

from ..config import Settings
from ..db import repo

log = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._notified: set[int] = set()

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None or tg_user.is_bot:
            return None
        if isinstance(event, Message) and event.chat.type != "private":
            return None  # бот работает только в личке
        s = self.settings
        is_admin = tg_user.id in s.admin_ids
        pre_allowed = is_admin or tg_user.id in s.allowed_ids or not s.is_private
        user = await repo.get_or_create_user(tg_user.id, tg_user.username, tg_user.full_name, pre_allowed)
        data["user"] = user
        data["is_admin"] = is_admin
        if user.is_allowed or is_admin:
            return await handler(event, data)

        text = "🔒 Бот закрытый. Доступ выдаёт администратор."
        if s.CONTACT:
            text += f"\nНаписать: {escape(s.CONTACT)}"
        text += f"\n\nВаш ID: <code>{tg_user.id}</code>"
        if isinstance(event, CallbackQuery):
            await event.answer("🔒 Нет доступа", show_alert=True)
        elif isinstance(event, Message):
            await event.answer(text)
        await self._notify_admins(data["bot"], tg_user.id, tg_user.full_name, tg_user.username)
        return None

    async def _notify_admins(self, bot: Bot, uid: int, name: str, username: str | None) -> None:
        if uid in self._notified or not self.settings.admin_ids:
            return
        self._notified.add(uid)
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        from .callbacks import AdminCB
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Дать доступ", callback_data=AdminCB(action="allow", uid=uid))
        who = escape(name) + (f" (@{escape(username)})" if username else "")
        for admin in self.settings.admin_ids:
            try:
                await bot.send_message(admin, f"👋 Новый посетитель без доступа: {who}\nID: <code>{uid}</code>",
                                       reply_markup=kb.as_markup())
            except Exception:
                log.debug("Не удалось уведомить админа %s", admin)
