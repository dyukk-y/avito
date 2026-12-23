"""Данные inline-кнопок (aiogram CallbackData, до 64 байт)."""
from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class ItemCB(CallbackData, prefix="it"):
    action: str   # q — вопросы, fav, full — подробнее, photos, deal — как торговаться, hide — кнопка карточек прошлых версий
    pk: int


class QCB(CallbackData, prefix="qs"):
    """Конструктор сообщения продавцу: маска выбранных вопросов хранится прямо в кнопке."""
    pk: int
    mask: int
    op: str       # t — переключить, done — собрать, quick — быстрые фразы, edit — к выбору, all/none
    i: int = 0
    st: str = ""  # f — подробно, s — коротко, "" — как в настройках


class SearchCB(CallbackData, prefix="se"):
    action: str   # open, filters, toggle, interval, setint, price, words_in, words_out, market, score, exact, best, …
    id: int = 0
    v: int = 0


class SetCB(CallbackData, prefix="st"):
    action: str   # quiet, digest, style, photos, sign, tpl, tpladd, tpldel, back
    v: int = 0


class FavCB(CallbackData, prefix="fv"):
    action: str   # open — сделка из уведомления, clean; del — крестики на списках прошлых версий
    id: int


class DealCB(CallbackData, prefix="dl"):
    """Избранное как сделка: этап, цель по цене, заметка, напоминание."""
    a: str        # list, open, stage, target, note, remind, rem, look — чек-лист, tick — шаг, halt — остановить поиск, del
    id: int = 0
    v: str = ""


class SafeCB(CallbackData, prefix="sf"):
    """🛡 Проверка переписки на обман."""
    a: str        # ask


class HomeCB(CallbackData, prefix="hm"):
    """Главный экран."""
    a: str        # show, idea, price, status, help
    v: int = 0


class AdminCB(CallbackData, prefix="ad"):
    action: str   # allow, deny
    uid: int


class AdmCB(CallbackData, prefix="adm"):
    """Панель администратора."""
    action: str
    v: str = ""


class SiteCB(CallbackData, prefix="sp"):
    """Личные настройки площадки (Авито / Дром)."""
    site: str
    a: str
    v: str = ""


class JunkCB(CallbackData, prefix="jk"):
    """Фильтр шлака: sc — avito / drom (профиль) или s<ID> (отдельное отслеживание)."""
    sc: str
    a: str
    k: str = ""


class FB(CallbackData, prefix="fb"):
    """Обратная связь по объявлению: «не то» → почему → бот подстраивает фильтры. pk — объявление, v — номер слова."""
    a: str        # menu, hide, seller, price, words, word, back, restore
    pk: int
    v: int = 0


class SellerCB(CallbackData, prefix="sl"):
    """Чёрный список продавцов."""
    a: str        # list, del
    v: int = 0
