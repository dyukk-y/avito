from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..advice import Advice, current
from ..db.models import Search, User
from ..prefs import SOUNDS, sound_of
from .callbacks import AdmCB, JunkCB, SearchCB, SellerCB, SetCB, SiteCB

BTN_SEARCHES = "🔎 Мои отслеживания"
BTN_NEW = "➕ Новое отслеживание"
BTN_FAV = "⭐ Избранное"
BTN_LINK = "💬 Разобрать объявление"
BTN_SETTINGS = "⚙️ Настройки"
BTN_HOME = "🏠 Главное"
BTN_PRICE = "💹 Сколько стоит?"
BTN_STATUS = "📊 Статус"            # этих двух кнопок в меню больше нет, но у кого-то открыта клавиатура прошлой версии
BTN_HELP = "❓ Помощь"
BTN_CANCEL = "✖️ Отмена"

MENU_BUTTONS = {BTN_SEARCHES, BTN_NEW, BTN_FAV, BTN_LINK, BTN_SETTINGS, BTN_HOME, BTN_PRICE, BTN_STATUS, BTN_HELP, BTN_CANCEL}

INTERVALS = [120, 180, 300, 600, 900, 1800, 3600]
QUIET_PRESETS = [(None, None), (23, 8), (0, 9), (22, 7), (1, 7)]
MARKET_STEPS = [0, 10, 20, 30]
SCORE_STEPS = [0, 50, 65, 80]
DIGEST_HOURS = [None, 9, 12, 18, 21]


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_NEW), KeyboardButton(text=BTN_SEARCHES)],
            [KeyboardButton(text=BTN_PRICE), KeyboardButton(text=BTN_LINK)],
            [KeyboardButton(text=BTN_HOME), KeyboardButton(text=BTN_FAV), KeyboardButton(text=BTN_SETTINGS)],
        ],
        resize_keyboard=True, is_persistent=True, input_field_placeholder="iphone 13 до 50к москва",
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
    def b(text: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=SearchCB(action=action, id=s.id).pack())

    kb = InlineKeyboardBuilder()
    for n, fix in enumerate(advice.fixes if (advice := current(s)) else []):
        kb.row(InlineKeyboardButton(text=f"✨ {fix.text}", callback_data=SearchCB(action="adv", id=s.id, v=n).pack()))
    kb.row(b("⏸ Пауза" if s.is_active else "▶️ Запустить", "toggle"), b("🔄 Проверить сейчас", "check"))
    kb.row(b("🏆 Лучшее сейчас", "best"), b("📋 Последние", "last"))
    kb.row(b("🎛 Фильтры ›", "filters"), b("🧩 Параметры", "params"))
    kb.row(b("📊 Аналитика", "stats"), b(f"🗑 Отсеяно: {s.junk_total or 0}", "skipped"))
    kb.row(b(f"⏱ {fmt_interval(s.interval)}", "interval"), b(SOUNDS[sound_of(s.silent, s.loud_good)], "silent"))
    kb.row(b("✏️ Название", "rename"), b("📄 Копия", "dup"), InlineKeyboardButton(text="🌐 На сайте", url=s.url))
    kb.row(b("⬅️ Все отслеживания", "list"), b("🗑 Удалить", "del"))
    return kb.as_markup()


def advice_kb(search_id: int, advice: Advice) -> InlineKeyboardMarkup:
    """Совет: поправки кнопками и два способа отказаться."""
    def b(text: str, action: str, v: int = 0) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=SearchCB(action=action, id=search_id, v=v).pack())

    kb = InlineKeyboardBuilder()
    for n, fix in enumerate(advice.fixes):
        kb.row(b(f"✨ {fix.text}", "adv", n))
    kb.row(b("🗑 Что отсеяно", "skipped"), b("Оставить как есть", "advno"))
    kb.row(b("Не советовать про это", "advoff"))
    return kb.as_markup()


def filters_kb(s: Search, junk: str, price: str, n_in: int, n_out: int, exact: bool | None) -> InlineKeyboardMarkup:
    """Все фильтры отслеживания на одном экране; exact=None — «только эта версия» здесь не имеет смысла."""
    def b(text: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=SearchCB(action=action, id=s.id).pack())

    kb = InlineKeyboardBuilder()
    kb.row(b(f"💰 Цена: {price}", "price"))
    kb.row(InlineKeyboardButton(text=f"🧹 Фильтр шлака: {junk} ›", callback_data=JunkCB(sc=f"s{s.id}", a="show").pack()))
    kb.row(b(f"🔥 Дешевле рынка: {'на ' + str(s.below_market) + '%+' if s.below_market else 'все'}", "market"),
           b(f"🏅 Оценка: {'от ' + str(s.min_score) if s.min_score else 'любая'}", "score"))
    kb.row(b("✅ Нужные слова" + (f" · {n_in}" if n_in else ""), "words_in"),
           b("🚫 Стоп-слова" + (f" · {n_out}" if n_out else ""), "words_out"))
    if exact is not None:
        kb.row(b(("✅ " if exact else "▫️ ") + "📐 Только эта версия (без Pro/Max/Plus…)", "exact"))
    kb.row(b("🗑 Что отсеяно", "skipped"), b("⬅️ К отслеживанию", "open"))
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
    kb.row(InlineKeyboardButton(text="📅 Сводка дня: " + (f"в {user.digest_hour}:00" if user.digest_hour is not None else "выкл"),
                                callback_data=SetCB(action="digest").pack()))
    kb.row(InlineKeyboardButton(text=f"✉️ Стиль сообщений: {'подробно' if user.msg_style != 'short' else 'коротко'}",
                                callback_data=SetCB(action="style").pack()))
    kb.row(InlineKeyboardButton(text=f"✍️ Подпись: {user.signature or 'нет'}", callback_data=SetCB(action="sign").pack()))
    kb.row(InlineKeyboardButton(text="🖼 Фото в карточках: " + ("да" if user.show_photos else "нет"),
                                callback_data=SetCB(action="photos").pack()))
    kb.row(InlineKeyboardButton(text="📝 Мои вопросы", callback_data=SetCB(action="tpl").pack()),
           InlineKeyboardButton(text="🚷 Чёрный список", callback_data=SellerCB(a="list").pack()))
    if is_admin:
        kb.row(InlineKeyboardButton(text="🛠 Администрирование бота", callback_data=AdmCB(action="home").pack()))
    return kb.as_markup()
