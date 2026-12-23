"""Тексты карточек объявлений и экранов вопросов продавцу."""
from __future__ import annotations

import re
from html import escape, unescape

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..analysis.facts import seller_facts, views_text
from ..analysis.market import Market
from ..analysis.questions import Prepared, compose_message, fmt_price, mask_to_selected
from ..analysis.score import Score
from ..analysis.text import Analysis, missing_info
from ..avito.parser import Listing
from ..avito.urls import CATEGORY_NAMES
from .callbacks import FB, QCB, FavCB, ItemCB

COPY_LIMIT = 256  # ограничение Telegram для кнопки «скопировать»


MESSAGE_LIMIT = 4096


def visible_len(html: str) -> int:
    """Длина так, как её считает Telegram: без тегов, эмодзи — за два знака."""
    return len(unescape(re.sub(r"<[^>]*>", "", html)).encode("utf-16-le")) // 2


def fit(lines: list[str], limit: int = MESSAGE_LIMIT, more: str = "") -> str:
    """Сколько целых строк поместится в сообщение. Резать готовый текст нельзя: оборванный тег Telegram не примет."""
    out: list[str] = []
    size = 0
    room = limit - (visible_len(more) + 1 if more else 0)
    for i, line in enumerate(lines):
        n = visible_len(line) + (1 if out else 0)
        if size + n > (limit if i == len(lines) - 1 else room):
            return "\n".join([*out, more] if more else out)
        out.append(line)
        size += n
    return "\n".join(out)


def money(value: int | None) -> str:
    return f"{fmt_price(value)} ₽" if value else "цена не указана"


def market_line(l: Listing, market: Market | None) -> str:
    """«💚 на 18% ниже похожих · медиана 45 000 ₽ (12 объявл.)»"""
    if not market or not l.price:
        return ""
    _, verdict = market.stats.verdict(l.price)
    if not verdict:
        return ""
    if market.similar:
        verdict = verdict.replace("дешевле рынка", "дешевле похожих").replace("ниже рынка", "ниже похожих").replace(
            "дороже рынка", "дороже похожих")
    return f"{verdict} · медиана {fmt_price(market.stats.median)} ₽ ({market.stats.count} объявл.)"


def card_text(l: Listing, a: Analysis, search_name: str = "", market: Market | None = None,
              kind: str = "new", old_price: int | None = None, max_len: int = 1000, score: Score | None = None) -> str:
    head = {"new": "🆕", "price": "📉", "link": "🔎", "free": "🔓"}.get(kind, "🆕")
    lines = [f"{head} <b>{escape(l.title)}</b>"]
    if kind == "free":
        lines.append("<b>Бронь сняли</b> — снова можно купить")

    price_line = f"💰 <b>{money(l.price)}</b>"
    if kind == "price" and old_price and l.price:
        drop = round((old_price - l.price) / old_price * 100)
        price_line += f"  <s>{fmt_price(old_price)} ₽</s> (−{drop}%)"
    rate = market_line(l, market)
    if rate:
        price_line += f"\n📊 {rate}"
    lines.append(price_line)
    if score:
        lines.append(escape(score.line()))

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
        lines.append(f"🔎 {escape(search_name)}" + (" · 🔬 проверено целиком" if l.is_full and kind != "link" else ""))
    text = "\n".join(lines)
    if visible_len(text) > max_len:  # подпись к фото ограничена 1024 символами: сначала жертвуем описанием
        lines = [line for line in lines if not line.startswith("\n<i>")]
        text = "\n".join(lines)
    return fit(lines, max_len) if visible_len(text) > max_len else text


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def card_keyboard(pk: int, url: str, in_favorites: bool = False, full: bool = False, app_url: str = "",
                  photos: int = 0) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔗 Открыть на Дроме" if "drom.ru" in url else "🔗 Открыть на Авито", url=url),
           InlineKeyboardButton(text="💬 Вопросы продавцу", callback_data=ItemCB(action="q", pk=pk).pack()))
    row = [InlineKeyboardButton(text="⭐ В избранном" if in_favorites else "⭐ В избранное",
                                callback_data=ItemCB(action="fav", pk=pk).pack()),
           InlineKeyboardButton(text="👎 Не то", callback_data=FB(a="menu", pk=pk).pack())]
    if not full:
        row.append(InlineKeyboardButton(text="🔍 Подробнее", callback_data=ItemCB(action="full", pk=pk).pack()))
    else:
        row.append(InlineKeyboardButton(text="🤝 Торг", callback_data=ItemCB(action="deal", pk=pk).pack()))
    kb.row(*row)
    last = []
    if photos > 1:
        last.append(InlineKeyboardButton(text=f"📷 Все фото ({photos})", callback_data=ItemCB(action="photos", pk=pk).pack()))
    if app_url:
        last.append(InlineKeyboardButton(text="📱 В приложении", web_app=WebAppInfo(url=f"{app_url}?item={pk}")))
    if last:
        kb.row(*last)
    return kb.as_markup()


def feedback_keyboard(pk: int, l: Listing) -> InlineKeyboardMarkup:
    """«👎 Не то» — почему? Каждый ответ сразу подстраивает фильтры."""
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🙈 Просто скрыть", callback_data=FB(a="hide", pk=pk).pack()))
    if l.seller_id:
        kb.row(InlineKeyboardButton(text="🚷 Не показывать этого продавца", callback_data=FB(a="seller", pk=pk).pack()))
    if l.price:
        kb.row(InlineKeyboardButton(text=f"💰 Дорого — искать дешевле {money(l.price)}",
                                    callback_data=FB(a="price", pk=pk).pack()))
    kb.row(InlineKeyboardButton(text="🔤 Не присылать с таким словом ›", callback_data=FB(a="words", pk=pk).pack()))
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=FB(a="back", pk=pk).pack()))
    return kb.as_markup()


def title_words(l: Listing) -> list[str]:
    """Слова названия, из которых можно сделать стоп-слово одним нажатием."""
    import re
    out: list[str] = []
    for w in re.findall(r"[A-Za-zА-Яа-яЁё]{2,}|\d{2,}", f"{l.title} {l.specs}"):
        w = w.lower().replace("ё", "е")
        if w not in out:
            out.append(w)
    return out[:12]


def words_keyboard(pk: int, words: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for i, w in enumerate(words):
        kb.button(text=f"🚫 {w}", callback_data=FB(a="word", pk=pk, v=i))
    kb.adjust(3)
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=FB(a="menu", pk=pk).pack()))
    return kb.as_markup()


def favorite_keyboard(url: str, fav_id: int | None = None) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if fav_id is not None:
        kb.row(InlineKeyboardButton(text="⭐ Открыть сделку", callback_data=FavCB(action="open", id=fav_id).pack()))
    kb.row(InlineKeyboardButton(text="🔗 Открыть на Дроме" if "drom.ru" in url else "🔗 Открыть на Авито", url=url))
    return kb.as_markup()


def full_text(l: Listing, a: Analysis, market: Market | None = None, score: Score | None = None,
              first_price: int | None = None) -> str:
    """Подробный разбор объявления (со страницы объявления). Не помещается — короче описание, а не выводы."""
    for size in (1800, 1000, 400, 0):
        lines = _full_lines(l, a, market, score, first_price, size)
        if visible_len("\n".join(lines)) <= MESSAGE_LIMIT - 200:              # запас на приписки «снято», «сайт ограничил»
            break
    return fit(lines, MESSAGE_LIMIT - 200)


def _full_lines(l: Listing, a: Analysis, market: Market | None, score: Score | None, first_price: int | None,
                size: int) -> list[str]:
    lines = [f"🔍 <b>{escape(l.title)}</b>", f"💰 <b>{money(l.price)}</b>"]
    if first_price and l.price and l.price < first_price:
        lines.append(f"📉 Подешевело с момента, как я его увидел: было {fmt_price(first_price)} ₽ "
                     f"(−{round((first_price - l.price) / first_price * 100)}%)")
    rate = market_line(l, market)
    if rate and market:
        lines.append(f"📊 {rate}\n     обычно {fmt_price(market.stats.low)}–{fmt_price(market.stats.high)} ₽")
    if score:
        lines.append(f"🏅 {score.label} · <b>{score.value}/100</b>")
        lines += [f"     + {escape(x)}" for x in score.plus[:5]] + [f"     − {escape(x)}" for x in score.minus[:4]]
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
    if about := seller_facts(l):
        lines.append(f"     {escape(' · '.join(about))}")
    if seen := views_text(l):
        lines.append(f"👁 {escape(seen[0].upper() + seen[1:])}")
    if l.has_delivery:
        lines.append("🚚 Можно купить с Авито Доставкой")
    if l.params:
        lines.append("\n<b>Характеристики:</b>")
        lines.extend(f"• {escape(_cut(k, 60))}: {escape(_cut(v, 120))}" for k, v in list(l.params.items())[:15])
    if l.description and size:
        lines.append(f"\n<b>Описание:</b>\n<blockquote expandable>{escape(_cut(l.description, size))}</blockquote>")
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
    return lines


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
