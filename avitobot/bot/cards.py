"""Тексты карточек объявлений и экранов вопросов продавцу."""
from __future__ import annotations

from html import escape

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..analysis.price import PriceStats
from ..analysis.questions import Prepared, compose_message, fmt_price, mask_to_selected
from ..analysis.text import Analysis, missing_info
from ..avito.parser import Listing
from ..avito.urls import CATEGORY_NAMES
from .callbacks import QCB, ItemCB

COPY_LIMIT = 256  # ограничение Telegram для кнопки «скопировать»


def money(value: int | None) -> str:
    return f"{fmt_price(value)} ₽" if value else "цена не указана"


def card_text(l: Listing, a: Analysis, search_name: str = "", stats: PriceStats | None = None,
              kind: str = "new", old_price: int | None = None, max_len: int = 1000) -> str:
    head = {"new": "🆕", "price": "📉", "link": "🔎"}.get(kind, "🆕")
    lines = [f"{head} <b>{escape(l.title)}</b>"]

    price_line = f"💰 <b>{money(l.price)}</b>"
    if kind == "price" and old_price and l.price:
        drop = round((old_price - l.price) / old_price * 100)
        price_line += f"  <s>{fmt_price(old_price)} ₽</s> (−{drop}%)"
    if stats and l.price:
        _, verdict = stats.verdict(l.price)
        if verdict:
            price_line += f"\n📊 {verdict} · медиана {fmt_price(stats.median)} ₽"
    lines.append(price_line)

    if l.specs:
        lines.append(f"⚙️ {escape(l.specs)}")
    meta = []
    if l.address:
        meta.append(f"📍 {escape(l.address)}")
    if l.date_text:
        meta.append(f"🕒 {escape(l.date_text)}")
    if meta:
        lines.append(" · ".join(meta))
    extra = []
    if l.has_delivery:
        extra.append("🚚 Авито Доставка")
    if a.condition:
        extra.append(f"✨ {escape(a.condition)}")
    if l.seller_type:
        extra.append(f"👤 {escape(l.seller_type)}")
    if l.seller_rating:
        extra.append(f"⭐ {escape(l.seller_rating)}")
    if extra:
        lines.append(" · ".join(extra))

    if l.description:
        lines.append(f"\n<i>{escape(_cut(l.description, 280))}</i>")

    for flag in a.flags[:2]:
        lines.append(f"⚠️ {escape(flag)}")
    missing = missing_info(a)
    if missing:
        lines.append(f"🧠 Не указано: {escape(', '.join(missing[:4]))} — спросите кнопкой «💬»")
    if search_name:
        lines.append(f"🔎 {escape(search_name)}")
    text = "\n".join(lines)
    if len(text) > max_len:  # подпись к фото ограничена 1024 символами: сначала жертвуем описанием
        lines = [line for line in lines if not line.startswith("\n<i>")]
        text = "\n".join(lines)
    if len(text) > max_len:
        text = "\n".join(lines[:2])
    return text


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def card_keyboard(pk: int, url: str, in_favorites: bool = False, full: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔗 Открыть на Дроме" if "drom.ru" in url else "🔗 Открыть на Авито", url=url),
           InlineKeyboardButton(text="💬 Вопросы продавцу", callback_data=ItemCB(action="q", pk=pk).pack()))
    row = [InlineKeyboardButton(text="⭐ В избранном" if in_favorites else "⭐ В избранное",
                                callback_data=ItemCB(action="fav", pk=pk).pack()),
           InlineKeyboardButton(text="🙈 Скрыть", callback_data=ItemCB(action="hide", pk=pk).pack())]
    if not full:
        row.append(InlineKeyboardButton(text="🔍 Подробнее", callback_data=ItemCB(action="full", pk=pk).pack()))
    kb.row(*row)
    return kb.as_markup()


def full_text(l: Listing, a: Analysis, stats: PriceStats | None = None) -> str:
    """Подробный разбор объявления (со страницы объявления)."""
    lines = [f"🔍 <b>{escape(l.title)}</b>", f"💰 <b>{money(l.price)}</b>"]
    if stats and l.price:
        diff, verdict = stats.verdict(l.price)
        if verdict:
            lines.append(f"📊 {verdict}\n     обычно {fmt_price(stats.low)}–{fmt_price(stats.high)} ₽, "
                         f"медиана {fmt_price(stats.median)} ₽ ({stats.count} объявл.)")
    lines.append(f"🏷 {'Дром' if l.site == 'drom' else 'Авито'} · {CATEGORY_NAMES.get(a.category, 'Разное')}")
    if l.specs:
        lines.append(f"⚙️ {escape(l.specs)}")
    if l.address:
        lines.append(f"📍 {escape(l.address)}")
    if l.date_text:
        lines.append(f"🕒 {escape(l.date_text)}")
    seller = " · ".join(x for x in (l.seller, l.seller_type, f"рейтинг {l.seller_rating}" if l.seller_rating else "") if x)
    if seller:
        lines.append(f"👤 {escape(seller)}")
    if l.has_delivery:
        lines.append("🚚 Можно купить с Авито Доставкой")
    if l.params:
        lines.append("\n<b>Характеристики:</b>")
        lines.extend(f"• {escape(k)}: {escape(v)}" for k, v in list(l.params.items())[:15])
    if l.description:
        lines.append(f"\n<b>Описание:</b>\n<blockquote expandable>{escape(_cut(l.description, 1800))}</blockquote>")
    lines.append("")
    lines.append("<b>🧠 Разбор:</b>")
    lines.append(f"• Состояние: {escape(a.condition) if a.condition else 'не указано — стоит спросить'}")
    missing = missing_info(a)
    if missing:
        lines.append(f"• Продавец не написал про: {escape(', '.join(missing))}")
    else:
        lines.append("• Основное продавец рассказал 👍")
    if a.flags:
        lines.extend(f"⚠️ {escape(f)}" for f in a.flags)
    else:
        lines.append("• Тревожных признаков не нашёл ✅")
    if l.site == "drom":
        lines.append("\n<i>Совет: не вносите предоплату и «бронь», сверьте VIN и номер ПТС с документами, "
                     "проверьте авто по базам ГИБДД/ФНП и на независимом сервисе до покупки.</i>")
    else:
        lines.append("\n<i>Совет: оплачивайте только при встрече или через Авито Доставку, "
                     "не переходите по ссылкам из переписки.</i>")
    return "\n".join(lines)[:4000]


# --------------------------------------------------------------- вопросы продавцу

def questions_text(l: Listing, a: Analysis, prepared: list[Prepared], mask: int) -> str:
    lines = [f"💬 <b>Вопросы продавцу</b>\n«{escape(_cut(l.title, 80))}» — {money(l.price)}"]
    missing = missing_info(a)
    if missing:
        lines.append(f"🧠 Продавец не указал: {escape(', '.join(missing))}")
    if a.flags:
        lines.append(f"⚠️ {escape(a.flags[0])}")
    n = bin(mask).count("1")
    lines.append(f"\nОтметьте вопросы ({n} выбрано) и нажмите «✅ Собрать» — получите готовое сообщение. "
                 "«⚡ Быстрые фразы» — копирование одного вопроса в одно касание.")
    return "\n".join(lines)


def questions_keyboard(pk: int, prepared: list[Prepared], mask: int, url: str, st: str = "") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    buttons = []
    for i, p in enumerate(prepared):
        on = mask >> i & 1
        buttons.append(InlineKeyboardButton(text=("✅ " if on else "▫️ ") + p.label,
                                            callback_data=QCB(pk=pk, mask=mask, op="t", i=i, st=st).pack()))
    for j in range(0, len(buttons), 2):
        kb.row(*buttons[j:j + 2])
    n = bin(mask).count("1")
    kb.row(InlineKeyboardButton(text=f"✅ Собрать сообщение ({n})" if n else "✅ Собрать сообщение",
                                callback_data=QCB(pk=pk, mask=mask, op="done", st=st).pack()))
    kb.row(InlineKeyboardButton(text="⚡ Быстрые фразы", callback_data=QCB(pk=pk, mask=mask, op="quick", st=st).pack()),
           InlineKeyboardButton(text="🧹 Сбросить", callback_data=QCB(pk=pk, mask=0, op="edit", st=st).pack()))
    kb.row(InlineKeyboardButton(text="🔗 Открыть объявление (там кнопка «Написать»)", url=url))
    return kb.as_markup()


def composed_text(message: str) -> str:
    hint = ("Нажмите «📋 Скопировать», откройте объявление → «Написать» и вставьте текст."
            if len(message) <= COPY_LIMIT else
            "Нажмите на текст ниже, чтобы скопировать, откройте объявление → «Написать» и вставьте.")
    return f"📨 <b>Готовое сообщение продавцу</b>\n{hint}\n\n<pre>{escape(message)}</pre>"


def composed_keyboard(pk: int, mask: int, message: str, url: str, st: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if len(message) <= COPY_LIMIT:
        kb.row(InlineKeyboardButton(text="📋 Скопировать", copy_text=CopyTextButton(text=message)))
    kb.row(InlineKeyboardButton(text="🔗 Открыть объявление", url=url))
    other = "s" if st != "s" else "f"
    kb.row(InlineKeyboardButton(text="✂️ Короче" if other == "s" else "📝 Подробнее",
                                callback_data=QCB(pk=pk, mask=mask, op="done", st=other).pack()),
           InlineKeyboardButton(text="✏️ Изменить вопросы", callback_data=QCB(pk=pk, mask=mask, op="edit", st=st).pack()))
    return kb.as_markup()


def quick_keyboard(pk: int, prepared: list[Prepared], mask: int, url: str, st: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for p in prepared[:14]:
        text = f"Здравствуйте! {p.text}"
        if len(text) <= COPY_LIMIT:
            kb.row(InlineKeyboardButton(text=f"📋 {p.label}", copy_text=CopyTextButton(text=text)))
    kb.row(InlineKeyboardButton(text="🔗 Открыть объявление", url=url))
    kb.row(InlineKeyboardButton(text="⬅️ К выбору вопросов", callback_data=QCB(pk=pk, mask=mask, op="edit", st=st).pack()))
    return kb.as_markup()


QUICK_TEXT = ("⚡ <b>Быстрые фразы</b>\nНажмите на кнопку — фраза скопируется. "
              "Затем откройте объявление → «Написать» и вставьте.")


def build_composed(prepared: list[Prepared], mask: int, l: Listing, style: str, signature: str) -> str:
    return compose_message(mask_to_selected(prepared, mask), l, style=style, signature=signature)
