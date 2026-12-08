"""Данные inline-кнопок (aiogram CallbackData, до 64 байт)."""
from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class ItemCB(CallbackData, prefix="it"):
    action: str   # q — вопросы, fav, hide, full — подробнее
    pk: int


class QCB(CallbackData, prefix="qs"):
    """Конструктор сообщения продавцу: маска выбранных вопросов хранится прямо в кнопке."""
    pk: int
    mask: int
    op: str       # t — переключить, done — собрать, quick — быстрые фразы, edit — к выбору, all/none
    i: int = 0
    st: str = ""  # f — подробно, s — коротко, "" — как в настройках


class SearchCB(CallbackData, prefix="se"):
    action: str   # open, toggle, interval, setint, price, words_in, words_out, market, rename, check, del, delok, list
    id: int = 0
    v: int = 0


class SetCB(CallbackData, prefix="st"):
    action: str   # quiet, style, photos, drop, sign, tpl, tpladd, tpldel, back
    v: int = 0


class FavCB(CallbackData, prefix="fv"):
    action: str   # del, q
    id: int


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
