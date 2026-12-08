from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..db.models import Search, User
from .callbacks import SearchCB, SetCB

BTN_SEARCHES = "🔎 Мои поиски"
BTN_NEW = "➕ Новый поиск"
BTN_FAV = "⭐ Избранное"
BTN_LINK = "💬 Разобрать объявление"
BTN_SETTINGS = "⚙️ Настройки"
BTN_STATUS = "📊 Статус"
BTN_HELP = "❓ Помощь"
BTN_CANCEL = "✖️ Отмена"

MENU_BUTTONS = {BTN_SEARCHES, BTN_NEW, BTN_FAV, BTN_LINK, BTN_SETTINGS, BTN_STATUS, BTN_HELP, BTN_CANCEL}

INTERVALS = [120, 180, 300, 600, 900, 1800, 3600]
QUIET_PRESETS = [(None, None), (23, 8), (0, 9), (22, 7), (1, 7)]
MARKET_STEPS = [0, 10, 20, 30]


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_SEARCHES), KeyboardButton(text=BTN_NEW)],
            [KeyboardButton(text=BTN_LINK), KeyboardButton(text=BTN_FAV)],
            [KeyboardButton(text=BTN_SETTINGS), KeyboardButton(text=BTN_STATUS), KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True, is_persistent=True, input_field_placeholder="Пришлите ссылку на Авито…",
    )


def cancel_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CANCEL)]], resize_keyboard=True)


def fmt_interval(sec: int) -> str:
    return f"{sec // 3600} ч" if sec >= 3600 and sec % 3600 == 0 else f"{sec // 60} мин"


def searches_list(searches: list[Search]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for s in searches:
        icon = "🟢" if s.is_active and not s.error_streak else ("🟠" if s.is_active else "⏸")
        kb.row(InlineKeyboardButton(text=f"{icon} {s.name}", callback_data=SearchCB(action="open", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="➕ Добавить поиск", callback_data=SearchCB(action="new").pack()))
    return kb.as_markup()


def search_card(s: Search) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="⏸ Пауза" if s.is_active else "▶️ Запустить",
                                callback_data=SearchCB(action="toggle", id=s.id).pack()),
           InlineKeyboardButton(text="🔄 Проверить сейчас", callback_data=SearchCB(action="check", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text=f"⏱ {fmt_interval(s.interval)}", callback_data=SearchCB(action="interval", id=s.id).pack()),
           InlineKeyboardButton(text="💰 Цена", callback_data=SearchCB(action="price", id=s.id).pack()),
           InlineKeyboardButton(text=f"🔥 Рынок −{s.below_market}%" if s.below_market else "🔥 Ниже рынка",
                                callback_data=SearchCB(action="market", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="✅ Нужные слова", callback_data=SearchCB(action="words_in", id=s.id).pack()),
           InlineKeyboardButton(text="🚫 Стоп-слова", callback_data=SearchCB(action="words_out", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="✏️ Название", callback_data=SearchCB(action="rename", id=s.id).pack()),
           InlineKeyboardButton(text="🔗 Ссылка", callback_data=SearchCB(action="relink", id=s.id).pack()),
           InlineKeyboardButton(text="🗑 Удалить", callback_data=SearchCB(action="del", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="🌐 Открыть выдачу", url=s.url),
           InlineKeyboardButton(text="⬅️ К списку", callback_data=SearchCB(action="list").pack()))
    return kb.as_markup()


def interval_picker(s: Search, min_interval: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for sec in INTERVALS:
        if sec < min_interval:
            continue
        mark = "• " if sec == s.interval else ""
        kb.button(text=f"{mark}{fmt_interval(sec)}", callback_data=SearchCB(action="setint", id=s.id, v=sec))
    kb.adjust(4)
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=SearchCB(action="open", id=s.id).pack()))
    return kb.as_markup()


def confirm_delete(s: Search) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🗑 Да, удалить", callback_data=SearchCB(action="delok", id=s.id).pack()),
           InlineKeyboardButton(text="Отмена", callback_data=SearchCB(action="open", id=s.id).pack()))
    return kb.as_markup()


def quiet_label(user: User) -> str:
    if user.quiet_from is None or user.quiet_to is None:
        return "выкл"
    return f"{user.quiet_from:02d}:00–{user.quiet_to:02d}:00"


def settings_kb(user: User) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=f"🌙 Тихие часы: {quiet_label(user)}", callback_data=SetCB(action="quiet").pack()))
    kb.row(InlineKeyboardButton(text=f"✉️ Стиль сообщений: {'подробно' if user.msg_style != 'short' else 'коротко'}",
                                callback_data=SetCB(action="style").pack()))
    kb.row(InlineKeyboardButton(text=f"✍️ Подпись: {user.signature or 'нет'}", callback_data=SetCB(action="sign").pack()))
    kb.row(InlineKeyboardButton(text="🖼 Фото в карточках: " + ("да" if user.show_photos else "нет"),
                                callback_data=SetCB(action="photos").pack()),
           InlineKeyboardButton(text="📉 Снижение цен: " + ("да" if user.notify_price_drop else "нет"),
                                callback_data=SetCB(action="drop").pack()))
    kb.row(InlineKeyboardButton(text="📝 Мои шаблоны вопросов", callback_data=SetCB(action="tpl").pack()))
    return kb.as_markup()
