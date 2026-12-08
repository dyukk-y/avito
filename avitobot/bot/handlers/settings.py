from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ...config import Settings
from ...db import repo
from ...db.models import User
from ...runtime import Runtime
from ..callbacks import SetCB
from ..keyboards import BTN_SETTINGS, MENU_BUTTONS, QUIET_PRESETS, cancel_menu, main_menu, settings_kb

router = Router(name="settings")


class SettingsForm(StatesGroup):
    signature = State()
    template = State()


def settings_text(user: User, settings: Settings) -> str:
    return ("⚙️ <b>Настройки</b>\n\n"
            "🟢 <b>Авито</b> и 🚗 <b>Дром</b> — у каждой площадки свои: 🧹 фильтр шлака, город, интервал, свежесть, "
            "снижение цены, звук, общие стоп-слова.\n"
            "🌙 <b>Тихие часы</b> — ночью уведомления копятся и приходят утром сводкой "
            f"(время {escape(settings.TIMEZONE)}).\n"
            "✉️ <b>Стиль сообщений</b> продавцу: подробно (приветствие + список вопросов) или коротко (одной строкой).\n"
            "✍️ <b>Подпись</b> — ваше имя в конце сообщения продавцу.\n"
            "📝 <b>Мои шаблоны</b> — свои вопросы, которые появятся в «💬 Вопросы продавцу».")


@router.message(Command("settings"))
@router.message(F.text == BTN_SETTINGS)
async def cmd_settings(message: Message, user: User, settings: Settings, state: FSMContext, rt: Runtime) -> None:
    await state.clear()
    await message.answer(settings_text(user, settings), reply_markup=settings_kb(user, rt.is_admin(user.id)))


async def _refresh(cb: CallbackQuery, user_id: int, settings: Settings, note: str = "", is_admin: bool = False) -> None:
    user = await repo.get_user(user_id)
    try:
        await cb.message.edit_text(settings_text(user, settings), reply_markup=settings_kb(user, is_admin))
    except TelegramBadRequest:
        pass
    await cb.answer(note)


@router.callback_query(SetCB.filter(F.action == "back"))
async def cb_back(cb: CallbackQuery, user: User, settings: Settings, is_admin: bool) -> None:
    await _refresh(cb, user.id, settings, is_admin=is_admin)


@router.callback_query(SetCB.filter(F.action == "quiet"))
async def cb_quiet(cb: CallbackQuery, user: User, settings: Settings, is_admin: bool) -> None:
    current = (user.quiet_from, user.quiet_to)
    idx = QUIET_PRESETS.index(current) if current in QUIET_PRESETS else 0
    start, end = QUIET_PRESETS[(idx + 1) % len(QUIET_PRESETS)]
    await repo.update_user(user.id, quiet_from=start, quiet_to=end)
    await _refresh(cb, user.id, settings, "Тихие часы выключены" if start is None else f"Тихо с {start}:00 до {end}:00",
                   is_admin=is_admin)


@router.callback_query(SetCB.filter(F.action == "style"))
async def cb_style(cb: CallbackQuery, user: User, settings: Settings, is_admin: bool) -> None:
    await repo.update_user(user.id, msg_style="short" if user.msg_style != "short" else "full")
    await _refresh(cb, user.id, settings, is_admin=is_admin)


@router.callback_query(SetCB.filter(F.action == "photos"))
async def cb_photos(cb: CallbackQuery, user: User, settings: Settings, is_admin: bool) -> None:
    await repo.update_user(user.id, show_photos=not user.show_photos)
    await _refresh(cb, user.id, settings, is_admin=is_admin)


@router.callback_query(SetCB.filter(F.action == "drop"))
async def cb_drop(cb: CallbackQuery, user: User, settings: Settings, is_admin: bool) -> None:
    await repo.update_user(user.id, notify_price_drop=not user.notify_price_drop)
    await _refresh(cb, user.id, settings, is_admin=is_admin)


@router.callback_query(SetCB.filter(F.action == "sign"))
async def cb_sign(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SettingsForm.signature)
    await cb.answer()
    await cb.message.answer("✍️ Как подписывать сообщения продавцу? Например: <code>Алексей</code>\n"
                            "Убрать подпись — <code>-</code>", reply_markup=cancel_menu())


@router.message(SettingsForm.signature, F.text, ~F.text.in_(MENU_BUTTONS))
async def set_signature(message: Message, state: FSMContext, user: User, settings: Settings, rt: Runtime) -> None:
    text = message.text.strip()
    await repo.update_user(user.id, signature="" if text in {"-", "—"} else text[:40])
    await state.clear()
    await message.answer("Сохранено ✅", reply_markup=main_menu())
    user = await repo.get_user(user.id)
    await message.answer(settings_text(user, settings), reply_markup=settings_kb(user, rt.is_admin(user.id)))


# --------------------------------------------------------------- шаблоны

async def _templates_view(user_id: int) -> tuple[str, object]:
    templates = await repo.list_templates(user_id)
    lines = ["📝 <b>Мои шаблоны вопросов</b>\n"]
    if templates:
        lines.extend(f"{n}. {escape(t.text)}" for n, t in enumerate(templates, 1))
    else:
        lines.append("Пока пусто. Добавьте вопросы, которые задаёте часто, например:\n"
                     "<i>«Можно оплатить переводом при получении?»</i>\n"
                     "<i>«Отправите в Казань через СДЭК?»</i>")
    kb = InlineKeyboardBuilder()
    for n, t in enumerate(templates, 1):
        kb.button(text=f"❌ {n}", callback_data=SetCB(action="tpldel", v=t.id))
    kb.adjust(6)
    if len(templates) < 8:
        kb.row(InlineKeyboardButton(text="➕ Добавить", callback_data=SetCB(action="tpladd").pack()))
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=SetCB(action="back").pack()))
    return "\n".join(lines), kb.as_markup()


@router.callback_query(SetCB.filter(F.action == "tpl"))
async def cb_tpl(cb: CallbackQuery, user: User) -> None:
    text, kb = await _templates_view(user.id)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()


@router.callback_query(SetCB.filter(F.action == "tpldel"))
async def cb_tpldel(cb: CallbackQuery, callback_data: SetCB, user: User) -> None:
    await repo.delete_template(user.id, callback_data.v)
    text, kb = await _templates_view(user.id)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer("Удалено")


@router.callback_query(SetCB.filter(F.action == "tpladd"))
async def cb_tpladd(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SettingsForm.template)
    await cb.answer()
    await cb.message.answer("Пришлите текст вопроса (до 200 символов).", reply_markup=cancel_menu())


@router.message(StateFilter(SettingsForm.template), F.text, ~F.text.in_(MENU_BUTTONS))
async def add_template(message: Message, state: FSMContext, user: User) -> None:
    text = " ".join(message.text.split())[:200]
    if len(text) < 3:
        await message.answer("Слишком коротко, пришлите вопрос целиком.")
        return
    await repo.add_template(user.id, text)
    await state.clear()
    await message.answer("✅ Шаблон добавлен — он появится в «💬 Вопросы продавцу».", reply_markup=main_menu())
    view, kb = await _templates_view(user.id)
    await message.answer(view, reply_markup=kb)
