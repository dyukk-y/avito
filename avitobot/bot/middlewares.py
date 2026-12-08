"""Регистрация пользователя, владелец бота и проверка доступа.

* Первый, кто написал боту (если ADMIN_IDS не задан), становится владельцем.
* В закрытом режиме доступ дают кнопкой «✅ Дать доступ» или пригласительной ссылкой t.me/<бот>?start=inv_<код>.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, Message, TelegramObject

from ..db import repo
from ..runtime import Runtime

log = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._notified: set[int] = set()

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None or tg_user.is_bot:
            return None
        if isinstance(event, Message) and event.chat.type != "private":
            return None  # бот работает только в личке
        rt = self.rt
        just_owner = False
        if not rt.has_owner:
            await rt.claim_owner(tg_user.id)
            just_owner = True
            log.info("Владелец бота: %s (%s)", tg_user.id, tg_user.full_name)

        invited = False
        if isinstance(event, Message) and event.text and event.text.startswith("/start inv_") and rt.invite_code:
            invited = event.text.split("inv_", 1)[1].strip() == rt.invite_code

        is_admin = rt.is_admin(tg_user.id)
        pre_allowed = is_admin or invited or tg_user.id in rt.settings.allowed_ids or not rt.is_private
        user = await repo.get_or_create_user(tg_user.id, tg_user.username, tg_user.full_name, pre_allowed)
        data["user"] = user
        data["is_admin"] = is_admin
        data["is_owner"] = tg_user.id == rt.owner_id
        data["just_owner"] = just_owner
        data["rt"] = rt
        if user.is_allowed or is_admin:
            return await handler(event, data)

        text = ("🔒 <b>Это личный бот.</b>\nПопросите у владельца пригласительную ссылку — "
                "или подождите, я уже сообщил ему о вас.")
        if rt.settings.CONTACT:
            text += f"\nКонтакт: {escape(rt.settings.CONTACT)}"
        if isinstance(event, CallbackQuery):
            await event.answer("🔒 Нет доступа", show_alert=True)
        elif isinstance(event, Message):
            await event.answer(text)
        await self._notify_admins(data["bot"], tg_user.id, tg_user.full_name, tg_user.username)
        return None

    async def _notify_admins(self, bot: Bot, uid: int, name: str, username: str | None) -> None:
        if uid in self._notified or not self.rt.admins:
            return
        self._notified.add(uid)
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        from .callbacks import AdminCB
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Дать доступ", callback_data=AdminCB(action="allow", uid=uid))
        who = escape(name) + (f" (@{escape(username)})" if username else "")
        for admin in self.rt.admins:
            try:
                await bot.send_message(admin, f"👋 Хочет пользоваться ботом: {who}\nID: <code>{uid}</code>",
                                       reply_markup=kb.as_markup())
            except Exception:
                log.debug("Не удалось уведомить админа %s", admin)
