"""🛡 Проверка сообщений и ссылок продавца на обман."""
from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from ...analysis.scam import Report, inspect
from ..callbacks import SafeCB
from ..keyboards import MENU_BUTTONS, cancel_menu, main_menu

router = Router(name="safety")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MARK = {"danger": "⛔", "caution": "⚠️", "calm": "✅"}
ASK = ("🛡 <b>Проверка на обман</b>\nПришлите или перешлите, что написал продавец, или ссылку, которую он дал. "
       "Скажу, на что это похоже и как поступить.\n\n<i>Сами по ссылке не переходите.</i>")


class ScamForm(StatesGroup):
    text = State()


def again_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🛡 Проверить ещё", callback_data=SafeCB(a="ask").pack())]])


def report_text(r: Report) -> str:
    lines = [f"{MARK[r.level]} <b>{r.title}</b>"]
    # адрес в <code> — чтобы поддельную ссылку нельзя было случайно нажать
    lines += [f"\n• <b>{escape(what.split(': ')[0])}</b>" + (f": <code>{escape(what.split(': ', 1)[1])}</code>" if ": " in what else "")
              + f"\n{escape(tip)}" for what, tip in r.found]
    return "\n".join([*lines, f"\n{escape(r.advice)}"])


async def ask(message: Message, state: FSMContext) -> None:
    await state.set_state(ScamForm.text)
    await message.answer(ASK, reply_markup=cancel_menu())


@router.message(Command("check"))
async def cmd_check(message: Message, state: FSMContext) -> None:
    await state.clear()
    await ask(message, state)


@router.callback_query(SafeCB.filter())
async def cb_ask(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await ask(cb.message, state)


@router.message(StateFilter(ScamForm), F.text | F.caption, ~F.text.in_(MENU_BUTTONS))
async def got_text(message: Message, state: FSMContext) -> None:
    await state.clear()
    text = (message.text or message.caption or "")[:4000]
    # ссылка может прятаться под обычным словом
    hidden = [e.url for e in message.entities or message.caption_entities or [] if e.type == "text_link" and e.url]
    await message.answer("Проверил 👇", reply_markup=main_menu())
    await message.answer(report_text(inspect("\n".join([text, *hidden]))), reply_markup=again_keyboard(), link_preview_options=NO_PREVIEW)


@router.message(StateFilter(ScamForm), ~F.text)
async def not_text(message: Message) -> None:
    await message.answer("Картинки читать не умею. Скопируйте текст сообщения или ссылку.", reply_markup=cancel_menu())
