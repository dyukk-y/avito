from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from ...db import repo
from ..callbacks import AdminCB

router = Router(name="admin")

ADMIN_HELP = ("🛠 <b>Админ</b>\n"
              "/users — пользователи\n"
              "/allow <code>ID</code> — выдать доступ\n"
              "/deny <code>ID</code> — забрать доступ (поиски встанут на паузу)\n"
              "/status — подробный статус с прокси и счётчиками запросов")


@router.message(Command("admin"))
async def cmd_admin(message: Message, is_admin: bool) -> None:
    if is_admin:
        await message.answer(ADMIN_HELP)


@router.message(Command("users"))
async def cmd_users(message: Message, is_admin: bool) -> None:
    if not is_admin:
        return
    rows = await repo.list_users(50)
    lines = [f"👥 <b>Пользователи</b> ({len(rows)}):"]
    for u, n in rows:
        mark = "✅" if u.is_allowed else "🔒"
        if u.is_blocked_bot:
            mark = "🚫"
        name = escape(u.full_name or "—") + (f" @{escape(u.username)}" if u.username else "")
        lines.append(f"{mark} <code>{u.id}</code> {name} — поисков {n}")
    await message.answer("\n".join(lines)[:4000])


@router.message(Command("allow", "deny"))
async def cmd_allow(message: Message, command: CommandObject, is_admin: bool) -> None:
    if not is_admin:
        return
    arg = (command.args or "").strip()
    if not arg.lstrip("-").isdigit():
        await message.answer(f"Формат: /{command.command} <code>ID</code>")
        return
    allow = command.command == "allow"
    await repo.set_user_allowed(int(arg), allow)
    await message.answer(("✅ Доступ выдан " if allow else "⛔ Доступ закрыт ") + f"<code>{arg}</code>")
    if allow:
        try:
            await message.bot.send_message(int(arg), "✅ Вам открыт доступ к боту. Нажмите /start")
        except Exception:
            pass


@router.callback_query(AdminCB.filter(F.action == "allow"))
async def cb_allow(cb: CallbackQuery, callback_data: AdminCB, is_admin: bool) -> None:
    if not is_admin:
        await cb.answer()
        return
    await repo.set_user_allowed(callback_data.uid, True)
    await cb.answer("Доступ выдан")
    await cb.message.edit_text(cb.message.html_text + "\n\n✅ Доступ выдан")
    try:
        await cb.bot.send_message(callback_data.uid, "✅ Вам открыт доступ к боту. Нажмите /start")
    except Exception:
        pass
