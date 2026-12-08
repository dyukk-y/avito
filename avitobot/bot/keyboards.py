from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..db.models import Search, User
from .callbacks import AdmCB, JunkCB, SearchCB, SetCB, SiteCB

BTN_SEARCHES = "🔎 Мои отслеживания"
BTN_NEW = "➕ Новое отслеживание"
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
        resize_keyboard=True, is_persistent=True, input_field_placeholder="Ссылка с Авито/Дрома или кнопка меню…",
    )


def cancel_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CANCEL)]], resize_keyboard=True)


def fmt_interval(sec: int) -> str:
    return f"{sec // 3600} ч" if sec >= 3600 and sec % 3600 == 0 else f"{sec // 60} мин"


def searches_list(searches: list[Search]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for s in searches:
        icon = "🟢" if s.is_active and not s.error_streak else ("🟠" if s.is_active else "⏸")
        site = "🚗" if s.site == "drom" else ""
        kb.row(InlineKeyboardButton(text=f"{icon} {site}{s.name} · {s.found}",
                                    callback_data=SearchCB(action="open", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="➕ Новое отслеживание", callback_data=SearchCB(action="new").pack()))
    if searches:
        kb.row(InlineKeyboardButton(text="⏸ Пауза для всех", callback_data=SearchCB(action="pauseall").pack()),
               InlineKeyboardButton(text="▶️ Запустить все", callback_data=SearchCB(action="runall").pack()))
    return kb.as_markup()


def search_card(s: Search) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="⏸ Пауза" if s.is_active else "▶️ Запустить",
                                callback_data=SearchCB(action="toggle", id=s.id).pack()),
           InlineKeyboardButton(text="🔄 Проверить сейчас", callback_data=SearchCB(action="check", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="🧩 Параметры", callback_data=SearchCB(action="params", id=s.id).pack()),
           InlineKeyboardButton(text="📊 Аналитика", callback_data=SearchCB(action="stats", id=s.id).pack()),
           InlineKeyboardButton(text="📋 Последние", callback_data=SearchCB(action="last", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text=f"⏱ {fmt_interval(s.interval)}", callback_data=SearchCB(action="interval", id=s.id).pack()),
           InlineKeyboardButton(text="💰 Цена", callback_data=SearchCB(action="price", id=s.id).pack()),
           InlineKeyboardButton(text=f"🔥 −{s.below_market}%" if s.below_market else "🔥 Выгодные",
                                callback_data=SearchCB(action="market", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="✅ Нужные слова", callback_data=SearchCB(action="words_in", id=s.id).pack()),
           InlineKeyboardButton(text="🚫 Стоп-слова", callback_data=SearchCB(action="words_out", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="🧹 Фильтр шлака", callback_data=JunkCB(sc=f"s{s.id}", a="show").pack()),
           InlineKeyboardButton(text=f"🗑 Отсеяно: {s.junk_total or 0}",
                                callback_data=SearchCB(action="skipped", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="🔕 Без звука" if s.silent else "🔔 Со звуком",
                                callback_data=SearchCB(action="silent", id=s.id).pack()),
           InlineKeyboardButton(text="✏️ Название", callback_data=SearchCB(action="rename", id=s.id).pack()),
           InlineKeyboardButton(text="📄 Копия", callback_data=SearchCB(action="dup", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="🌐 Открыть на сайте", url=s.url),
           InlineKeyboardButton(text="🗑 Удалить", callback_data=SearchCB(action="del", id=s.id).pack()))
    kb.row(InlineKeyboardButton(text="⬅️ Все отслеживания", callback_data=SearchCB(action="list").pack()))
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


def settings_kb(user: User, is_admin: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🟢 Авито — мои настройки", callback_data=SiteCB(site="avito", a="show").pack()),
           InlineKeyboardButton(text="🚗 Дром — мои настройки", callback_data=SiteCB(site="drom", a="show").pack()))
    kb.row(InlineKeyboardButton(text=f"🌙 Тихие часы: {quiet_label(user)}", callback_data=SetCB(action="quiet").pack()))
    kb.row(InlineKeyboardButton(text=f"✉️ Стиль сообщений: {'подробно' if user.msg_style != 'short' else 'коротко'}",
                                callback_data=SetCB(action="style").pack()))
    kb.row(InlineKeyboardButton(text=f"✍️ Подпись: {user.signature or 'нет'}", callback_data=SetCB(action="sign").pack()))
    kb.row(InlineKeyboardButton(text="🖼 Фото в карточках: " + ("да" if user.show_photos else "нет"),
                                callback_data=SetCB(action="photos").pack()))
    kb.row(InlineKeyboardButton(text="📝 Мои шаблоны вопросов", callback_data=SetCB(action="tpl").pack()))
    if is_admin:
        kb.row(InlineKeyboardButton(text="🛠 Администрирование бота", callback_data=AdmCB(action="home").pack()))
    return kb.as_markup()
