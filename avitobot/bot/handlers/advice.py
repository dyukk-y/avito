"""💡 Советы по отслеживаниям: принять, вернуть как было, не советовать."""
from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from ... import advisor
from ...db import repo
from ...db.models import User
from ...monitor.service import Monitor
from ..callbacks import SearchCB

router = Router(name="advice")


@router.callback_query(SearchCB.filter(F.action.in_({"adv", "advno", "advoff", "advundo"})))
async def cb_advice(cb: CallbackQuery, callback_data: SearchCB, user: User, monitor: Monitor) -> None:
    s, a = await repo.get_search(callback_data.id, user.id), callback_data.action
    if s is None:
        await cb.answer("Отслеживание уже удалено", show_alert=True)
        return
    name = f"«{escape(s.name)}»"
    if a == "adv":
        fix = await advisor.apply(s, callback_data.v, user, monitor)
        if fix is None:
            await cb.answer("Совет устарел: фильтры с тех пор поменялись", show_alert=True)
            return
        text = f"✅ <b>{name}: поменял</b>\n{escape(fix.label)}."
        text += ("\nЗаново запоминаю выдачу, дальше пришлю только новое." if fix.do in ("price", "wide") else
                 "\nТо, что подходит уже сейчас, — в «🏆 Лучшее»." if fix.do not in ("sound", "rule_on") else "")
        rows = [[_b("🏆 Лучшее", "best", s.id), _b("↩️ Вернуть как было", "advundo", s.id)], [_b("⚙️ К отслеживанию", "open", s.id)]]
    elif a == "advundo":
        if not await advisor.undo(s, monitor):
            await cb.answer("Фильтры с тех пор поменялись — вернуть уже нечего", show_alert=True)
            return
        text, rows = f"↩️ {name}: всё как было.", [[_b("⚙️ К отслеживанию", "open", s.id)]]
    else:
        await advisor.dismiss(s, forever=a == "advoff")
        text = f"Хорошо, {name} больше не обсуждаем." if a == "advoff" else f"Хорошо, {name} оставляю как есть."
        rows = [[_b("⚙️ К отслеживанию", "open", s.id)]]
    await cb.answer()
    try:
        await cb.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except TelegramBadRequest:
        pass


def _b(text: str, action: str, search_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=SearchCB(action=action, id=search_id).pack())
