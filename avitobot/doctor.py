"""🩺 Самопроверка: бот открывает настоящие Авито и Дром и говорит, что прочиталось, а что нет и что с этим делать.

Сайты меняют вёрстку без предупреждения. Узнать об этом лучше от бота, чем по тишине в чате.
Подробности (отчёт и сами страницы) складываются в архив: по нему видно, что именно поменялось.

`python -m avitobot.doctor` — проверка запасного браузера при сборке Docker-образа.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import sys
import time
import zipfile
from collections import deque
from dataclasses import dataclass, field
from html import escape

from . import sites
from .avito import state
from .avito.parser import BlockedError, Listing
from .db import repo
from .db.models import User

log = logging.getLogger(__name__)

# Если своих отслеживаний на площадке ещё нет: ходовые запросы, где объявления есть всегда
SAMPLES = {"avito": ("iPhone 13 (для примера)", "https://www.avito.ru/all/telefony?q=iphone+13"),
           "drom": ("Toyota Camry (для примера)", "https://auto.drom.ru/toyota/camry/")}
FIELDS = {"avito": {"price": "цена", "address": "место", "date_text": "дата", "image_url": "фото", "description": "описание"},
          "drom": {"price": "цена", "address": "город", "date_text": "дата", "image_url": "фото", "specs": "характеристики"}}
VITAL = ("price", "image_url", "address")          # без них карточка почти бесполезна
MIN_CARDS = 5
IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
PROXY_HELP = ("Подождите полчаса: чаще всего это проходит само. Если нет — добавьте мобильный или резидентский прокси России: "
              "/admin → «🌐 Прокси».")


def coverage(listings: list[Listing], site: str) -> dict[str, int]:
    """У скольких карточек прочиталось каждое поле."""
    return {name: sum(1 for l in listings if getattr(l, name)) for name in FIELDS[site]}


def lost_fields(listings: list[Listing], site: str) -> list[str]:
    """Важные поля, которых нет почти ни у кого. На живой выдаче так не бывает — значит, поменялась страница."""
    if len(listings) < MIN_CARDS:
        return []
    got = coverage(listings, site)
    return [FIELDS[site][name] for name in VITAL if got[name] < 0.2 * len(listings)]


# ------------------------------------------------------------------ наблюдение во время обычной работы

class Watch:
    """Копит впечатления от последних проверок: одна странная страница — случайность, шесть подряд — новая вёрстка."""
    DEPTH = 6

    def __init__(self) -> None:
        self.last: dict[str, deque[str]] = {site: deque(maxlen=self.DEPTH) for site in FIELDS}
        self.told: dict[str, float] = {}

    def note(self, site: str, listings: list[Listing], blank: bool) -> str:
        """Возвращает, о чём пора сказать владельцу, или пустую строку. blank — страница без карточек и без объяснений."""
        if not blank and len(listings) < MIN_CARDS:
            return ""
        lost = lost_fields(listings, site)
        trouble = "объявления не находятся" if blank else f"не читается: {', '.join(lost)}" if lost else ""
        log_, now = self.last[site], time.monotonic()
        log_.append(trouble)
        if len(log_) < self.DEPTH or not all(log_) or now - self.told.get(site, -1e9) < 3 * 86400:
            return ""
        self.told[site] = now
        return trouble


def trouble_text(site: str, what: str) -> str:
    return (f"🩺 <b>Похоже, {sites.NAMES[site]} поменял страницу</b>\nУже {Watch.DEPTH} проверок подряд {what}. "
            "Уведомления могут не приходить или приходить неполными.\n\nНажмите «Самопроверка»: покажу, что именно сломалось, "
            "и соберу файл, по которому это можно исправить.")


# ------------------------------------------------------------------ самопроверка

@dataclass
class SiteCheck:
    site: str
    name: str
    url: str
    seconds: float = 0
    via: str = ""                     # http | browser
    listings: list[Listing] = field(default_factory=list)
    trouble: str = ""                 # blocked | gone | net | blank | markup | "" — всё хорошо
    detail: str = ""
    item: Listing | None = None
    item_url: str = ""
    item_error: str = ""
    pages: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.trouble

    @property
    def weak(self) -> list[str]:
        """Поля, которых нет больше чем у половины карточек: не беда, но знать стоит."""
        got = coverage(self.listings, self.site)
        return [title for name, title in FIELDS[self.site].items() if got[name] * 2 < len(self.listings)]


async def pick(site: str, user: User) -> tuple[str, str]:
    """Что открыть: своё отслеживание человека, если есть, — тогда проверяется ровно то, что нужно ему."""
    mine = [s for s in await repo.list_searches(user.id) if s.site == site and s.kind == "search"]
    mine.sort(key=lambda s: (not s.is_active, -s.last_count))
    return (mine[0].name, mine[0].url) if mine else SAMPLES[site]


async def examine(site: str, fetcher, name: str, url: str) -> SiteCheck:
    c = SiteCheck(site, name, url)
    try:
        html = await asyncio.wait_for(fetcher.get(url, use_cache=False), timeout=150)
    except BlockedError as exc:
        c.trouble, c.detail = "blocked", str(exc)
        return c
    except LookupError:
        c.trouble = "gone"
        return c
    except Exception as exc:
        c.trouble, c.detail = "net", str(exc) or type(exc).__name__
        return c
    c.via, c.seconds = fetcher.last.get(site, ("", 0.0))
    c.pages["search"] = html
    c.listings, empty = await sites.read_search(site, html)
    if not c.listings:
        c.trouble = "" if empty else "blank"
        return c
    if lost := lost_fields(c.listings, site):
        c.trouble, c.detail = "markup", ", ".join(lost)
    for l in c.listings[:2]:                          # первое могли снять, пока мы смотрели
        c.item_url, c.item_error = l.url, ""
        try:
            page = await asyncio.wait_for(fetcher.get(l.url, use_cache=False), timeout=90)
        except LookupError:
            c.item_error = "объявление уже сняли"
            continue
        except Exception as exc:
            c.item_error = f"сайт не дал открыть ({str(exc) or type(exc).__name__})"
            break
        c.pages["item"] = page
        c.item = await sites.read_item(site, page, l.url)
        break
    return c


async def run(user: User, fetcher) -> list[SiteCheck]:
    async def one(site: str) -> SiteCheck:
        return await examine(site, fetcher, *await pick(site, user))
    return list(await asyncio.gather(*(one(site) for site in FIELDS)))


def _count(c: SiteCheck) -> str:
    got, n = coverage(c.listings, c.site), len(c.listings)
    return ", ".join(f"{title} {'у всех' if got[name] == n else got[name]}" for name, title in FIELDS[c.site].items())


def _item_line(c: SiteCheck) -> str:
    if c.item_error:
        return f"⚠️ Страница объявления: {escape(c.item_error[:150])}"
    if c.item is None:
        return "⚠️ Страница объявления открылась, но прочитать её не вышло"
    i = c.item
    parts = [("описание", bool(i.description)), ("цена", bool(i.price)), (f"фото: {len(i.images)}", bool(i.images)),
             (f"характеристик: {len(i.params)}", bool(i.params))]
    good, bad = [t for t, ok in parts if ok], [t.split(":")[0] for t, ok in parts if not ok]
    return ("⚠️ " if not i.description and not i.params else "") + "Страница объявления: " + (", ".join(good) or "пусто") + (
        f"; нет: {', '.join(bad)}" if bad else "")


def site_lines(c: SiteCheck, proxies: int) -> list[str]:
    head = f"{sites.ICONS[c.site]} <b>{sites.NAMES[c.site]}</b>"
    name = f"«{escape(c.name)}»"
    if c.trouble == "blocked":
        return [f"{head} ⛔ не пускает: {escape(c.detail)}", "👉 " + (
            PROXY_HELP if not proxies else "Прокси, похоже, заблокированы. Проверьте их: /admin → «🌐 Прокси» → «🧪 Проверить».")]
    if c.trouble == "net":
        return [f"{head} ⛔ не отвечает: {escape(c.detail[:150])}",
                "👉 " + ("Проверьте прокси: /admin → «🌐 Прокси» → «🧪 Проверить»." if proxies else
                         "Подождите немного и повторите. Если не поможет, хостинг мог закрыть доступ к сайту — нужен прокси.")]
    if c.trouble == "gone":
        return [f"{head} ⚠️ страницы {name} больше нет", "👉 Откройте это отслеживание и поправьте запрос."]
    if c.trouble == "blank":
        return [f"{head} ⚠️ страница {name} открылась, но объявлений в ней не видно",
                "👉 Либо сайт просит подтвердить, что вы не робот, либо поменял страницу. Повторите через полчаса; не прошло — "
                "нужен файл с подробностями, кнопка ниже."]
    if not c.listings:
        return [f"{head} ✅ открывается", f"По запросу {name} сейчас ничего не продают — так говорит сам сайт."]
    mark = "✅ всё читается" if c.ok else f"⚠️ не читается: {escape(c.detail)}"
    speed = f"{c.seconds:.1f}".replace(".", ",") + " с" + (" через запасной браузер" if c.via == "browser" else "")
    lines = [f"{head} {mark}", f"{name}: объявлений {len(c.listings)}, открылось за {speed}", f"В карточках: {_count(c)}", _item_line(c)]
    if c.trouble == "markup":
        lines.append("👉 Сайт поменял страницу. Нужен файл с подробностями, кнопка ниже: по нему это исправляется.")
    return lines


def report(checks: list[SiteCheck], proxies: int, extra: list[str]) -> str:
    bad = [c for c in checks if not c.ok]
    head = "всё в порядке" if not bad else "есть что поправить"
    blocks = ["\n".join(site_lines(c, proxies)) for c in checks]
    return f"🩺 <b>Самопроверка: {head}</b>\n\n" + "\n\n".join(blocks) + ("\n\n" + "\n".join(extra) if extra else "")


def dossier(checks: list[SiteCheck], text: str, secrets: list[str]) -> bytes:
    """Архив для разбора: отчёт и сами страницы. Адреса серверов и прокси вычищаем — их в файле быть не должно."""
    def clean(s: str) -> str:
        for x in secrets:
            s = s.replace(x, "***") if x else s
        return IP.sub("0.0.0.0", s)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        lines = [re.sub(r"<[^>]+>", "", text), ""]
        for c in checks:
            lines += [f"[{c.site}] {c.url}", f"объявление: {c.item_url or '—'}", f"итог: {c.trouble or 'ok'} {c.detail}"]
            lines += [f"  {l.item_id} | {l.title} | {l.price} | {l.address} | {l.date_text} | фото {bool(l.image_url)}"
                      for l in c.listings[:10]]
            if c.site == "avito":
                facts = state.item(list(state.blobs(c.pages.get("item", ""))))
                lines += [f"из данных страницы: объявлений {len(state.offers(c.pages.get('search', '')))}, об объявлении: "
                          + (", ".join(k for k, v in facts.items() if v not in (None, "", {})) if facts else "ничего")]
            for kind, html in c.pages.items():
                z.writestr(f"{c.site}_{kind}.html", clean(html))
        z.writestr("report.txt", clean("\n".join(lines)))
    return buf.getvalue()


# ------------------------------------------------------------------ сборка образа

async def _browser() -> str:
    from .app import _find_chromium
    from .avito.fetcher import BrowserFetcher
    b = BrowserFetcher(_find_chromium())
    try:
        got = await asyncio.wait_for(b.fetch("data:text/html,<h1>ok</h1>", None), timeout=60)
        return "" if "ok" in got.html else "страница не открылась"
    except Exception as exc:
        return f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        await b.close()


if __name__ == "__main__":
    problem = asyncio.run(_browser())
    print("Запасной браузер:", problem or "работает")
    sys.exit(1 if problem else 0)
