"""Регистрация пользователя, владелец бота и проверка доступа.

* Первый, кто написал боту (если ADMIN_IDS не задан), становится владельцем. Если база пропала, а бот уже кому-то
  принадлежал, — только прежний владелец (см. vault.py).
* Бот всегда закрытый. Доступ: кнопка «✅ Пустить» в заявке или одноразовая ссылка t.me/<бот>?start=inv_<код>.
* Отклонённых («🚫 Отклонить») бот полностью игнорирует. Посторонним отвечает не чаще раза в 10 минут.
"""
from __future__ import annotations

import logging
import time
from html import escape
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, InaccessibleMessage, Message, TelegramObject

from ..db import repo
from ..runtime import Runtime
from .keyboards import MENU_BUTTONS

log = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._notified: set[int] = set()
        self._answered: dict[int, float] = {}

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None or tg_user.is_bot:
            return None
        if isinstance(event, Message) and event.chat.type != "private":
            return None  # бот работает только в личке
        rt = self.rt
        just_owner = False
        if not rt.has_owner and rt.may_own(tg_user.id):
            await rt.claim_owner(tg_user.id)
            just_owner = True
            log.info("Владелец бота: %s (%s)", tg_user.id, tg_user.full_name)

        if tg_user.id in rt.banned:
            if isinstance(event, CallbackQuery):
                await event.answer()
            return None

        is_admin = rt.is_admin(tg_user.id)
        user = await repo.get_user(tg_user.id)
        invited = False
        if (isinstance(event, Message) and event.text and event.text.startswith("/start inv_")
                and not (user and user.is_allowed) and not is_admin):
            invited = await rt.use_invite(event.text.split("inv_", 1)[1].strip())
        pre_allowed = is_admin or invited or tg_user.id in rt.settings.allowed_ids
        user = await repo.get_or_create_user(tg_user.id, tg_user.username, tg_user.full_name, pre_allowed)
        data["user"] = user
        data["is_admin"] = is_admin
        data["is_owner"] = tg_user.id == rt.owner_id
        data["just_owner"] = just_owner
        data["invited"] = invited
        data["rt"] = rt
        if user.is_allowed or is_admin:
            if isinstance(event, CallbackQuery) and isinstance(event.message, InaccessibleMessage):
                await event.answer("Это сообщение уже недоступно. Откройте нужное заново из меню", show_alert=True)
                return None
            waiting = data.get("raw_state") or ""
            if (waiting and not waiting.startswith("Wiz:") and isinstance(event, Message) and event.text
                    and (event.text.startswith("/") or event.text in MENU_BUTTONS)):
                # /cancel или «⚙️ Настройки» посреди ввода — это не текст рассылки и не название города
                await data["state"].clear()
                data["raw_state"] = None
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            await event.answer("🔒 Нет доступа", show_alert=True)
            return None
        if isinstance(event, Message):
            now = time.monotonic()
            if now - self._answered.get(tg_user.id, -1e9) > 600:
                self._answered[tg_user.id] = now
                bad_invite = bool(event.text and event.text.startswith("/start inv_"))
                text = ("🔒 <b>Это закрытый бот.</b>\n"
                        + ("Эта пригласительная ссылка уже использована или устарела. Попросите новую.\n"
                           if bad_invite else "Попросите у владельца пригласительную ссылку.\n")
                        + ("Я передал владельцу вашу заявку." if rt.admins else
                           "\nЕсли это ваш бот, а вы сменили аккаунт Telegram, добавьте на хостинге переменную "
                           f"<code>ADMIN_IDS={tg_user.id}</code> и перезапустите его."))
                if rt.settings.CONTACT:
                    text += f"\nКонтакт: {escape(rt.settings.CONTACT)}"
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
        kb.button(text="✅ Пустить", callback_data=AdminCB(action="allow", uid=uid))
        kb.button(text="🚫 Отклонить", callback_data=AdminCB(action="ban", uid=uid))
        who = escape(name) + (f" (@{escape(username)})" if username else "")
        for admin in self.rt.admins:
            try:
                await bot.send_message(admin, f"👋 <b>Заявка на доступ</b>: {who}\nID: <code>{uid}</code>\n"
                                       "<i>«Отклонить» — бот перестанет ему отвечать совсем.</i>",
                                       reply_markup=kb.as_markup())
            except Exception:
                log.debug("Не удалось уведомить админа %s", admin)
