"""Фоновый мониторинг: планировщик проверок, отбор новых объявлений, отправка уведомлений."""
from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardMarkup, LinkPreviewOptions

from .. import sites
from ..analysis.junk import RULES, fingerprint, query_tokens, relevance_miss
from ..analysis.market import Market
from ..analysis.price import compute_stats
from ..analysis.score import Score
from ..avito.fetcher import Fetcher
from ..avito.parser import BlockedError, Listing, RestingError
from ..bot.cards import card_keyboard, card_text, favorite_keyboard, fit, money
from ..config import Settings
from ..db import repo
from ..db.models import Favorite, Item, Pending, Search, User
from ..deals import ACTIVE, stage_label
from ..doctor import Watch
from ..prefs import dump_rules, search_query, search_rules
from ..shelf import Shelf
from .judge import JUNK_MARK, MARKET_REASONS, NO_WORDS, PRICE_REASONS, Judge, Verdict, merge_full

log = logging.getLogger(__name__)
Still = Callable[[], Awaitable[bool]]
Queued = tuple[Pending, Item, Search, Judge, Verdict]

MAX_CARDS_PER_CHECK = 10   # больше — пришлём сводкой, чтобы не заспамить
MAX_PAGES = 3              # если новых столько, что первая страница новая целиком, — смотрим следующие
DEEP_LIMIT = {"avito": 4, "drom": 8}        # сколько объявлений открывать за одну проверку
DEEP_PAUSE = timedelta(minutes=30)          # сайт ограничил доступ — временно обходимся карточками
FAVORITE_EVERY = timedelta(hours=6)
STOP_AFTER_404 = 3
ADVICE_HOURS = (12, 20)                     # советы — не новости, ночью и утром с ними не лезем
TG_DOWN = timedelta(minutes=1)              # Telegram не отвечает — столько не ждём его на каждой карточке, а копим очередь
FLOOD = 8                                   # столько «новых» сразу после пустой выдачи — это вся выдача, а не новинки
NIGHT_PACE = 3                              # в тихие часы карточки всё равно ждут утра — проверяем втрое реже
SHUT_OUT = timedelta(hours=2)               # столько сайт не пускает — пора сказать человеку
EMPTY_PAGE = "сайт отдал страницу без объявлений — возможно, просил подтвердить, что вы не робот"


def in_quiet(hour: int, start: int | None, end: int | None) -> bool:
    if start is None or end is None or start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


@dataclass
class Note:
    user_id: int
    text: str
    kb: InlineKeyboardMarkup | None = None
    silent: bool = False
    urgent: bool = False                 # ответ на то, что человек сделал только что: тихие часы не помеха


@dataclass
class CheckResult:
    ok: bool
    total: int = 0
    new: int = 0
    sent: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    price_drops: int = 0
    error: str = ""
    first_run: bool = False
    notes: list[str] = field(default_factory=list)
    deep: int = 0              # сколько объявлений открыто и проверено целиком


class Monitor:
    def __init__(self, bot: Bot, fetcher: Fetcher, settings: Settings) -> None:
        self.bot = bot
        self.fetcher = fetcher
        self.settings = settings
        self._task: asyncio.Task | None = None
        self._running: set[int] = set()
        self._sem = asyncio.Semaphore(max(1, settings.MAX_PARALLEL_FETCH))
        self._bg: set[asyncio.Task] = set()
        self.started_at = datetime.now()
        self.last_loop: datetime | None = None
        self.total_sent = 0
        self.total_deep = 0
        self._deep_off: dict[str, datetime] = {}
        self._fav_task: asyncio.Task | None = None
        self._minute_task: asyncio.Task | None = None
        self._tg_down_until: datetime | None = None
        self.shelf = Shelf(settings)
        self.watch = Watch()
        self._advised: dict[int, date] = {}
        self._shut: dict[str, tuple[datetime, datetime]] = {}      # площадка → с какого времени не пускает и когда пробовали
        self._shut_told: dict[str, set[int]] = {}          # площадка → кому об этом уже сказали
        self._notes: dict[str, Note] = {}                  # что бот хочет сказать о своей работе, когда будет можно
        self.on_trouble = None               # колбэк (площадка, что не так): сайт, похоже, поменял страницу

    # ------------------------------------------------------------ жизненный цикл

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="monitor-loop")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        tasks = list(self._bg)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)   # дать сохранить недоставленное до закрытия базы

    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    def now_local(self) -> datetime:
        return datetime.now(self.settings.tz)

    async def _loop(self) -> None:
        last_cleanup = datetime.min
        last_flush = datetime.min
        while True:
            try:
                self.last_loop = datetime.now()
                due = await repo.due_searches(repo.utcnow(), limit=20)
                for search in due:
                    if search.id in self._running:
                        continue
                    self._running.add(search.id)
                    self._spawn(self._guarded_check(search))
                if datetime.now() - last_flush > timedelta(minutes=1):
                    last_flush = datetime.now()
                    if self._minute_task is None or self._minute_task.done():       # прошлая минута ещё не доделана
                        self._minute_task = self._spawn(self._minute_jobs())
                if datetime.now() - last_cleanup > timedelta(hours=6):
                    last_cleanup = datetime.now()
                    removed = await repo.cleanup_items(self.settings.KEEP_ITEMS_DAYS)
                    if removed:
                        log.info("Очистка: удалено %d старых объявлений", removed)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Ошибка в цикле мониторинга")
            await asyncio.sleep(5)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return task

    async def _minute_jobs(self) -> None:
        """Раз в минуту: отложенные уведомления, сводка дня, избранное. Сбой одного не мешает остальным."""
        for job in (self.send_reminders, self.tell_waiting, self.flush_pending, self.send_digests, self.send_advice):
            try:
                await job()
            except Exception:
                log.exception("Сбой фоновой задачи %s", job.__name__)
        if self._fav_task is None or self._fav_task.done():
            self._fav_task = self._spawn(self._guarded_favorite())

    async def _guarded_favorite(self) -> None:
        try:
            await self.check_favorite()
        except Exception:
            log.exception("Сбой проверки избранного")

    async def _guarded_check(self, search: Search) -> None:
        try:
            async with self._sem:
                current = await repo.get_search(search.id)      # пока ждали очереди, могли удалить, поменять, остановить
                if current is not None and current.is_active:
                    await self.check(current)
        except Exception:
            log.exception("Сбой проверки поиска %s", search.id)
        finally:
            self._running.discard(search.id)

    def is_checking(self, search_id: int) -> bool:
        return search_id in self._running

    async def check_now(self, search_id: int, quiet: bool = False, wait: float = 0) -> CheckResult:
        """Проверка по кнопке «🔄 Проверить сейчас». wait — сколько секунд ждать, если фоновая проверка уже идёт."""
        deadline = asyncio.get_running_loop().time() + wait
        while search_id in self._running and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.5)
        if search_id in self._running:
            return CheckResult(ok=False, error="проверка уже идёт")
        search = await repo.get_search(search_id)
        if not search:
            return CheckResult(ok=False, error="поиск не найден")
        self._running.add(search_id)
        try:
            async with self._sem:
                return await self.check(search, manual=True, quiet=quiet)
        finally:
            self._running.discard(search_id)

    # ------------------------------------------------------------ проверка одного поиска

    async def check(self, search: Search, manual: bool = False, quiet: bool = False) -> CheckResult:
        try:
            return await self._check(search, manual, quiet)
        finally:
            self.shelf.forget(search.id)         # ленту в приложении могли собрать посреди проверки — без последних новинок

    async def _check(self, search: Search, manual: bool, quiet: bool) -> CheckResult:
        now = repo.utcnow()
        site = search.site or "avito"
        try:
            html = await self.fetcher.get(search.url, use_cache=not manual, patient=not manual)
            size = len(html)
            listings, empty = await sites.read_search(site, html)
            del html                                     # страница весит мегабайты, а проверка может идти минуты
        except Exception as exc:
            failed: Exception | None = exc
        else:
            failed = None

        # пока грузилась страница, пользователь мог изменить, остановить или удалить отслеживание
        url = search.url
        current = await self._still_wanted(search, url, manual)
        if current is None:
            return CheckResult(ok=False, error="отслеживание изменено во время проверки")
        search = current
        if isinstance(failed, LookupError):
            return await self._on_not_found(search, failed, now, quiet)
        if isinstance(failed, BlockedError):
            await self._shut_out(site, search.user_id)
        if isinstance(failed, RestingError):
            return await self._on_rest(search, failed, now)
        if failed is not None:
            return await self._on_error(search, failed, now)
        await self._let_in(site)
        self._notes.pop(f"fail:{search.id}", None)       # наладилось раньше, чем успел пожаловаться

        # пустая выдача бывает и на законных основаниях, но если сайт об этом не говорит — покажем в статусе
        warning = "" if listings or empty else EMPTY_PAGE
        if (trouble := self.watch.note(site, listings, blank=bool(warning))) and self.on_trouble:
            self._spawn(self.on_trouble(site, trouble))
        if warning:
            log.info("Поиск %s: карточек не найдено (размер страницы %d)", search.id, size)
        user = await repo.get_user(search.user_id)
        if user is None:
            return CheckResult(ok=False, error="нет пользователя")
        if not search.initialized:
            return await self._first_run(search, user, listings, now, quiet, warning)
        if len(listings) >= FLOOD and not await repo.has_items(search.id):
            # раньше страница приходила пустой, и вот выдача открылась: запоминаем её, а не шлём всё подряд как новинки
            return await self._first_run(search, user, listings, now, quiet=False)

        known = await repo.known_items(search.id, [l.item_id for l in listings])
        listings = await self._more_pages(search, listings, known)
        fresh = [l for l in listings if l.item_id not in known]
        result = CheckResult(ok=True, total=len(listings), new=len(fresh))

        judge = await Judge.build(search, user, self.settings, [l.item_id for l in listings])
        judge.learn_prices(fresh)
        if judge.rules:
            judge.ctx.seen = await repo.fp_seen(search.id, [fingerprint(l) for l in fresh])
            judge.ctx.elsewhere = await repo.notified_elsewhere(user.id, [l.item_id for l in fresh], search.id)

        passed: list[tuple[Listing, Verdict]] = []
        rejected: list[tuple[Listing, Verdict]] = []
        for l in fresh:
            await asyncio.sleep(0)
            v = judge.judge(l, check_words=not judge.defer_words)
            judge.ctx.remember(l)   # два одинаковых объявления в одной выдаче — второе считаем повтором
            (passed if v.ok else rejected).append((l, v))
        await self._save_rejected(search, rejected, result)

        # Лучшие — первыми: их раньше проверим целиком и раньше пришлём
        passed.sort(key=lambda x: -(x[1].score.value if x[1].score else 0))
        in_quiet_now = in_quiet(self.now_local().hour, user.quiet_from, user.quiet_to)
        overflow: list[Item] = []
        sent_or_queued = 0

        async def still() -> bool:
            """Отслеживание ещё нужно? Заодно судья узнаёт, что человек поменял за это время."""
            cur, who = await self._still_wanted(search, url, manual), await repo.get_user(user.id)
            if cur is None or who is None:
                return False
            await judge.refresh(cur, who, self.settings)
            return True
        for listing, verdict in passed:
            listing, verdict = await self._deep_check(judge, listing, verdict, result)
            if not await still():
                log.info("Поиск %s изменён во время проверки — остальное не отправляю", search.id)
                break                              # не запомненное найдётся снова, когда отслеживание запустят
            verdict = judge.again(listing, verdict)
            if verdict.ok and "dupe" in judge.rules and await repo.notified_elsewhere(user.id, [listing.item_id], search.id):
                # пока открывали объявление, его уже прислало соседнее отслеживание
                verdict = Verdict(reason=f"{JUNK_MARK} {RULES['dupe'].reason}", rule="dupe")
            if not verdict.ok:
                await self._save_rejected(search, [(listing, verdict)], result)
                continue
            item = (await repo.add_items(search.id, [listing], notified=True))[0]
            sent_or_queued += 1
            if in_quiet_now:
                await repo.add_pending(user.id, item.id, "new")
            elif result.sent < MAX_CARDS_PER_CHECK:
                if await self._deliver(user, item, listing, search, verdict, mute=judge.muted(listing, verdict)):
                    result.sent += 1
                elif (fresh_user := await repo.get_user(user.id)) is None or fresh_user.is_blocked_bot:
                    break                          # бота заблокировали: остальное найдётся, когда человек вернётся
            else:
                overflow.append(item)
        if overflow:
            try:
                await self._send_overflow(user.id, search, overflow)
            except Exception as exc:
                log.warning("Сводка по поиску %s не доставлена (%s) — повторю позже", search.id, exc)
                for item in overflow:
                    await repo.add_pending(user.id, item.id, "new")

        freed = await self._freed(judge, listings, known, result, in_quiet_now, still)
        await self._price_drops(judge, [l for l in listings if l.item_id not in freed], known, result, in_quiet_now, still)
        await repo.touch_items(search.id, [l.item_id for l in listings])      # одна отметка времени на всю выдачу
        junk = sum(n for r, n in result.skipped.items() if r.startswith(JUNK_MARK))
        await repo.finish_check(search.id, url, found=sent_or_queued, junk=junk,
                                **self._ok_fields(search, user, now, len(listings), warning))
        await self._remember_market(search.id)
        if sent_or_queued or result.price_drops:
            log.info("Поиск %s «%s»: новых %d, отправлено %d, снижений цены %d, проверено целиком %d, отсеяно %s",
                     search.id, search.name, sent_or_queued, result.sent, result.price_drops, result.deep, result.skipped)
        return result

    async def _still_wanted(self, search: Search, url: str, manual: bool) -> Search | None:
        """Отслеживание в его нынешнем виде — или None, если его удалили, поменяли выдачу или поставили на паузу."""
        cur = await repo.get_search(search.id)
        return cur if cur is not None and cur.url == url and (manual or cur.is_active) else None

    async def _save_rejected(self, search: Search, rejected: list[tuple[Listing, Verdict]], result: CheckResult) -> None:
        for _, v in rejected:
            label = "стоп-слова" if v.reason.startswith("стоп-слово") else v.reason
            result.skipped[label] = result.skipped.get(label, 0) + 1
        await repo.add_items(search.id, [l for l, _ in rejected], notified=False,
                             reasons={l.item_id: v.reason for l, v in rejected})

    async def _first_run(self, search: Search, user: User, listings: list[Listing], now: datetime,
                         quiet: bool, warning: str = "") -> CheckResult:
        """Запоминаем текущую выдачу — и сразу размечаем в ней шлак, чтобы цены и «🏆 Лучшее» считались честно."""
        result = CheckResult(ok=True, total=len(listings), first_run=True, notes=[f"⚠️ Сейчас {warning}."] if warning else [])
        known = await repo.known_items(search.id, [l.item_id for l in listings])
        fresh = [l for l in listings if l.item_id not in known]
        result.new = len(fresh)
        note = await self._relevance_guard(search, user, listings)
        if note:
            result.notes.append(note)
            search = await repo.get_search(search.id) or search
        judge = await Judge.build(search, user, self.settings, [l.item_id for l in listings])
        judge.learn_prices(fresh)
        good, junk, busy = [], [], []
        for l in fresh:
            await asyncio.sleep(0)                       # разбор полусотни объявлений не должен задерживать ответы на кнопки
            v = judge.judge(l, check_words=False, check_age=False)
            judge.ctx.remember(l)
            (junk if v.reason.startswith(JUNK_MARK) else busy if v.reason == repo.RESERVED else good).append((l, v))
        await repo.add_items(search.id, [l for l, _ in good], notified=False)
        await self._save_rejected(search, junk + busy, result)
        await repo.touch_items(search.id, list(known))       # уже знакомые по прежней ссылке — тоже часть новой выдачи
        await repo.finish_check(search.id, search.url, junk=len(junk), initialized=True,
                                **self._ok_fields(search, user, now, len(listings), warning))
        await self._remember_market(search.id)
        if not quiet:
            stats = compute_stats([l.price for l, _ in good if l.price])
            text = (f"✅ <b>{_esc(search.name)}</b>: запомнил {len(listings)} объявлений в выдаче"
                    + (f", из них 🧹 шлак — {len(junk)}" if junk else "") + ".\n"
                    f"Дальше присылаю только <b>новые</b> — проверка каждые {search.interval // 60} мин.")
            if stats:
                text += (f"\n📊 Цены сейчас: обычно {money(stats.low)} – {money(stats.high)}, "
                         f"медиана {money(stats.median)}")
            if not listings:
                text += ("\n\n⚠️ В выдаче не нашлось ни одного объявления. Если на сайте они есть — "
                         "возможно, сайт показал проверку. Бот попробует снова и сам запомнит выдачу, когда она откроется.")
            if note:
                text += f"\n\n{note}"
            waited = search.initialized or bool(search.error_streak)      # человек давно занят другим — или ночь
            await self.tell(f"first:{search.id}", Note(search.user_id, text, urgent=not waited))
        return result

    async def _remember_market(self, search_id: int) -> None:
        """Цены сегодняшней выдачи — точка на графике «куда идёт рынок»."""
        now = self.now_local()
        midnight = repo.utcnow() - timedelta(hours=now.hour, minutes=now.minute, seconds=now.second)
        stats = compute_stats(await repo.prices_since(search_id, midnight), 5)
        if stats and await repo.get_search(search_id) is not None:
            await repo.save_market_day(search_id, now.date().isoformat(), stats.median, stats.low, stats.high, stats.count)

    async def _more_pages(self, search: Search, listings: list[Listing], known: dict[str, Item]) -> list[Listing]:
        """Бот был выключен или объявлений очень много: первая страница новая целиком — значит, есть пропущенные."""
        if len(listings) < 20:
            return listings
        out = list(listings)
        page_new = len(listings) - len(known)
        size = len(listings)
        for page in range(2, MAX_PAGES + 1):
            if page_new < 0.9 * size:
                break
            try:
                html = await self.fetcher.get(sites.page_url(search.site or "avito", search.url, page), use_cache=False, patient=True)
                extra, _ = await sites.read_search(search.site or "avito", html)
            except Exception as exc:
                log.info("Поиск %s: страница %d не открылась (%s)", search.id, page, exc)
                break
            have = {l.item_id for l in out}
            extra = [l for l in extra if l.item_id not in have]
            if not extra:
                break
            old = await repo.known_items(search.id, [l.item_id for l in extra])
            known.update(old)
            out += extra
            page_new, size = len(extra) - len(old), len(extra)
        return out

    # ------------------------------------------------------------ глубокая проверка

    def deep_paused(self, site: str) -> bool:
        until = self._deep_off.get(site)
        return until is not None and datetime.now() < until

    def _pause_deep(self, site: str) -> None:
        self._deep_off[site] = datetime.now() + DEEP_PAUSE
        log.info("%s ограничил доступ: полная проверка объявлений на паузе %s", sites.NAMES.get(site, site), DEEP_PAUSE)

    async def _deep_check(self, judge: Judge, l: Listing, v: Verdict, result: CheckResult) -> tuple[Listing, Verdict]:
        """🔬 Открывает объявление и ещё раз прогоняет фильтры — уже по полному описанию и данным продавца.

        В карточке выдачи описание обрезано (а на Дроме его нет совсем), поэтому «требует ремонта», «без ПТС» или
        «магазин» часто видны только внутри. Если сайт не даёт открыть — решаем по карточке, объявление не теряется.
        """
        site = judge.search.site or "avito"
        full: Listing | None = None
        if judge.prefs["deep"] and not self.deep_paused(site) and result.deep < DEEP_LIMIT.get(site, 4):
            result.deep += 1
            self.total_deep += 1
            try:
                full = merge_full(l, await asyncio.wait_for(self.load_full(l.url, patient=True), timeout=60))
            except LookupError:
                return l, Verdict(reason=repo.GONE)
            except BlockedError:
                self._pause_deep(site)
            except Exception as exc:
                log.info("Не удалось открыть %s: %s", l.url, exc)
        if full is None:
            if judge.defer_words:                       # описания так и не увидели — судим по тому, что есть
                v = judge.judge(l, repeat=True)
                if v.reason == NO_WORDS:
                    return l, v
            return l, v
        if full.closed:
            return full, Verdict(reason=repo.GONE)
        return full, judge.judge(full, repeat=True)

    # ------------------------------------------------------------ бронь сняли

    async def _freed(self, judge: Judge, listings: list[Listing], known: dict[str, Item], result: CheckResult,
                     in_quiet_now: bool, still: Still) -> set[str]:
        """🔓 Подходило, но было забронировано, а теперь снова продаётся: для человека это новое объявление."""
        done: set[str] = set()
        for l in listings:
            old = known.get(l.item_id)
            if old is None or old.skip_reason != repo.RESERVED or l.reserved is not False:
                continue
            done.add(l.item_id)
            if not await still():
                break
            v, shown = judge.recheck(old, l), l
            if v.ok and not old.is_full:
                shown, v = await self._deep_check(judge, l, v, result)
                if not await still():
                    break                                # отслеживание удалили, изменили или остановили
                v = judge.again(shown, v)
                if shown.is_full:
                    await repo.save_full_item(old.id, shown)
            await repo.update_item(old.id, skip_reason=v.reason[:80], notified=v.ok, price=l.price, base_price=l.price)
            if not v.ok:
                continue
            result.sent += 1
            if in_quiet_now:
                await repo.add_pending(judge.user.id, old.id, "free")
            else:
                await self._deliver(judge.user, old, shown, judge.search, v, kind="free", mute=judge.muted(shown, v))
        return done

    # ------------------------------------------------------------ снижение цены

    async def _price_drops(self, judge: Judge, listings: list[Listing], known: dict[str, Item], result: CheckResult,
                           in_quiet_now: bool, still: Still) -> None:
        """Считаем от последней цены, о которой знает пользователь: пять раз по −2% — это тоже −10%."""
        drop_min = int(judge.prefs["drop"]) / 100
        s = judge.search
        changed = []
        for l in listings:
            old = known.get(l.item_id)
            if old is None or l.price is None:
                continue
            # подешевело, пока было забронировано: тогда промолчали, а теперь его снова можно купить
            missed = bool(l.reserved is False and drop_min > 0 and not old.skip_reason and old.base_price
                          and (old.base_price - l.price) / old.base_price >= drop_min)
            if l.price != old.price or missed:
                changed.append(l)
        favs = await repo.favorites_among(judge.user.id, [l.item_id for l in changed])
        for l in changed:
            if not await still():
                return                                   # запустят снова — цену сравним с той же, прежней
            old = known[l.item_id]
            if l.price != old.price:
                await repo.add_price_point(l.item_id, l.price)
            fav = favs.get(l.item_id)
            if fav and fav.stage in ACTIVE and fav.price and l.price < fav.price and not in_quiet_now:
                await self._favorite_drop(judge.user, fav, l.price)      # ⭐ важнее обычного «подешевело» — и второй раз не пишем
                await repo.update_item(old.id, price=l.price, base_price=l.price, last_seen=repo.utcnow())
                result.price_drops += 1
                continue
            base = old.base_price or old.price
            # раньше не подходило только по цене, а теперь подходит — для пользователя это новое объявление
            was_dear = bool(old.price and l.price < old.price and (
                old.skip_reason.startswith(PRICE_REASONS) or (not old.skip_reason and s.max_price and old.price > s.max_price)))
            dropped = bool(drop_min > 0 and base and l.price < base and (base - l.price) / base >= drop_min
                           and not old.skip_reason.startswith(JUNK_MARK))
            new_base = None if base else l.price
            if was_dear or dropped:
                v = judge.recheck(old, l)
                shown = l
                if v.ok and not old.is_full:             # раньше не открывали — самое время прочитать целиком
                    shown, v = await self._deep_check(judge, l, v, result)
                    if not await still():
                        return
                    v = judge.again(shown, v)
                    if shown.is_full:
                        await repo.save_full_item(old.id, shown)
                if v.ok:
                    was = old.price if was_dear else base
                    await repo.update_item(old.id, price=l.price, base_price=l.price, last_seen=repo.utcnow(),
                                           **({"skip_reason": "", "notified": True} if was_dear else {}))
                    result.price_drops += 1
                    if in_quiet_now:
                        await repo.add_pending(judge.user.id, old.id, "price", was)
                    else:
                        await self._deliver(judge.user, old, shown, s, v, kind="price", old_price=was,
                                            mute=judge.muted(l, v))
                    continue
                if not old.notified:                     # не подошло и после снижения — запомним почему
                    await repo.update_item(old.id, skip_reason=v.reason[:80])
            await repo.update_item_price(old.id, l.price, base_price=new_base)

    async def _relevance_guard(self, search: Search, user: User, listings: list[Listing]) -> str:
        """Если названия в выдаче почти не содержат слов запроса (синонимы, другое написание),
        правило «не по запросу» отсеяло бы всё подряд — выключаем его для этого отслеживания."""
        rules = search_rules(search, user, self.settings)
        tokens = query_tokens(search_query(search))
        if "relevance" not in rules or not tokens or len(listings) < 5:
            return ""
        misses = sum(1 for l in listings if relevance_miss(f"{l.title} {l.specs}", tokens))
        if misses / len(listings) <= 0.6:
            return ""
        await repo.update_search(search.id, junk=dump_rules(rules - {"relevance"}, search.site or "avito"))
        return ("🎯 В названиях объявлений этой выдачи редко встречаются слова вашего запроса, поэтому правило "
                "«не по запросу» для этого отслеживания выключено — иначе оно отсеяло бы почти всё.")

    def _ok_fields(self, search: Search, user: User, now: datetime, count: int, warning: str = "") -> dict:
        return dict(checks=Search.checks + 1, last_check_at=now, last_ok_at=now, last_error=warning,
                    error_streak=0, last_count=count, next_check_at=now + timedelta(seconds=int(self._pace(search, user))))

    def _pace(self, search: Search, user: User) -> float:
        """Через сколько секунд проверить снова. Ночью реже: меньше запросов — реже блокировки, а к утру вернёмся к обычному."""
        usual = search.interval * random.uniform(0.85, 1.2)
        local = self.now_local()
        if not in_quiet(local.hour, user.quiet_from, user.quiet_to):
            return usual
        left = ((user.quiet_to - local.hour) % 24) * 3600 - local.minute * 60 - local.second
        return max(usual, min(usual * NIGHT_PACE, 3600, left + random.uniform(0, 60)))

    async def _on_not_found(self, search: Search, exc: Exception, now: datetime, quiet: bool) -> CheckResult:
        """404. У работавшего отслеживания это бывает и случайно, поэтому останавливаем не с первого раза."""
        seen = search.error_streak + 1 if "404" in (search.last_error or "") else 1
        if search.initialized and seen < STOP_AFTER_404:
            return await self._on_error(search, exc, now, streak=seen)
        await repo.update_search(search.id, is_active=False, last_error=str(exc), last_check_at=now)
        if not quiet:
            await self.tell(f"fail:{search.id}", Note(
                search.user_id, f"⛔ Отслеживание «{_esc(search.name)}» остановлено: {_esc(str(exc))}. "
                                "Проверьте параметры в разделе «🔎 Мои отслеживания».", urgent=not search.initialized))
        return CheckResult(ok=False, error=str(exc))

    async def _on_rest(self, search: Search, exc: RestingError, now: datetime) -> CheckResult:
        """Сайт просил паузу: это не новая ошибка, просто вернёмся, когда она кончится — и не все сразу."""
        reason = f"{sites.NAMES[search.site or 'avito']} ограничил доступ ({exc})"
        await repo.update_search(search.id, last_error=reason,
                                 next_check_at=now + timedelta(seconds=int(exc.seconds + random.uniform(5, 60))))
        return CheckResult(ok=False, error=reason)

    async def _shut_out(self, site: str, user_id: int) -> None:
        """Сайт не пускает уже давно. Говорим один раз на площадку, а не про каждое отслеживание."""
        now = datetime.now()
        since, last = self._shut.get(site, (now, now))
        if now - last > timedelta(hours=3):              # с прошлой неудачи никто не пробовал (отслеживания стояли на паузе)
            since = now
        self._shut[site] = (since, now)
        told = self._shut_told.setdefault(site, set())
        if now - since < SHUT_OUT or user_id in told:
            return
        told.add(user_id)
        name = sites.NAMES[site]
        text = (f"⏳ <b>{name} не пускает уже больше двух часов</b>\n"
                "Так сайт отвечает, когда запросов с одного адреса слишком много. Отслеживания целы: пробую сам, с паузами, "
                "и напишу, когда откроется.\n\n"
                "Если это повторяется, проверяйте реже или добавьте мобильный либо резидентский прокси России: "
                "<code>/admin</code> → «🌐 Прокси».")
        if self._notes.pop(f"open:{site}:{user_id}", None) is None:       # ещё не успел сказать, что открылось, — и говорить не о чем
            await self.tell(f"shut:{site}:{user_id}", Note(user_id, text, silent=True))

    async def _let_in(self, site: str) -> None:
        self._shut.pop(site, None)
        for user_id in self._shut_told.pop(site, ()):
            if self._notes.pop(f"shut:{site}:{user_id}", None) is None:   # открылось раньше, чем человек узнал о проблеме
                text = f"✅ <b>{sites.NAMES[site]} снова открывается</b>, отслеживания работают."
                await self.tell(f"open:{site}:{user_id}", Note(user_id, text, silent=True))

    async def tell(self, key: str, note: Note) -> None:
        """Сообщение о работе самого бота. Ночью и без связи подождёт; key — чтобы отменить его, если всё наладится."""
        self._notes[key] = note
        await self.tell_waiting()

    async def tell_waiting(self) -> None:
        for key, note in list(self._notes.items()):
            user = await repo.get_user(note.user_id)
            if user and not note.urgent and in_quiet(self.now_local().hour, user.quiet_from, user.quiet_to):
                continue
            if self._notes.pop(key, None) is None or user is None:
                continue
            try:
                await self._send_text(note.user_id, note.text, note.kb, silent=note.silent)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Сообщение пользователю %s не доставлено (%s) — повторю позже", note.user_id, exc)
                self._notes.setdefault(key, note)
                return

    async def _on_error(self, search: Search, exc: Exception, now: datetime,
                        streak: int | None = None) -> CheckResult:
        streak = streak or search.error_streak + 1
        reason = str(exc) or type(exc).__name__
        if isinstance(exc, BlockedError):
            reason = f"{sites.NAMES[search.site or 'avito']} ограничил доступ ({exc})"
        # экспоненциальная пауза: интервал × 2^n, но не больше часа
        delay = min(search.interval * 2 ** min(streak - 1, 4), 3600)
        await repo.update_search(search.id, error_streak=streak, last_error=reason[:500], checks=Search.checks + 1,
                                 last_check_at=now, next_check_at=now + timedelta(seconds=int(delay)))
        log.warning("Поиск %s: ошибка #%d — %s; следующая попытка через %d c", search.id, streak, reason, delay)
        if streak in (5, 20) and not isinstance(exc, BlockedError):          # про блокировку — отдельное сообщение, одно на сайт
            await self.tell(f"fail:{search.id}", Note(
                search.user_id, f"⚠️ Поиск «{_esc(search.name)}» не удаётся проверить уже {streak} раз подряд.\n"
                                f"Причина: {_esc(reason)}\n\n"
                                "Продолжу попытки сам. Если так и будет, нажмите <code>/admin</code> → «🩺 Самопроверка»: "
                                "она скажет, в чём дело."))
        return CheckResult(ok=False, error=reason)

    # ------------------------------------------------------------ отправка

    @property
    def tg_down(self) -> bool:
        return self._tg_down_until is not None and datetime.now() < self._tg_down_until

    async def _deliver(self, user: User, item: Item, listing: Listing, search: Search, v: Verdict, kind: str = "new",
                       old_price: int | None = None, mute: bool | None = None, queued: bool = False) -> bool:
        """Отправка, которая не теряет объявления: не вышло (сеть, перезапуск) — в очередь, уйдёт через минуту.

        queued — объявление уже в очереди: при неудаче просто остаётся там."""
        try:
            if self.tg_down and not queued:
                raise ConnectionError("Telegram не отвечает")
            return await self.send_card(user, item, listing, search, v.market, kind, old_price, mute, v.score)
        except asyncio.CancelledError:
            if not queued:
                await repo.add_pending(user.id, item.id, kind, old_price)
            raise
        except Exception as exc:
            if queued:
                raise
            log.warning("Карточка %s не доставлена (%s) — повторю позже", item.item_id, exc)
            await repo.add_pending(user.id, item.id, kind, old_price)
            return False

    async def send_card(self, user: User, item: Item, listing: Listing, search: Search,
                        market: Market | None, kind: str = "new", old_price: int | None = None,
                        mute: bool | None = None, score: Score | None = None) -> bool:
        from ..analysis.text import analyze
        a = analyze(listing, search.url or listing.url, market.stats.median if market and market.similar else None)
        kb = card_keyboard(item.id, listing.url, app_url=self.settings.app_url, photos=len(listing.images))
        silent = bool(search.silent) if mute is None else mute
        texts = dict(search_name=search.name, market=market, kind=kind, old_price=old_price, score=score)
        if user.show_photos and listing.image_url:
            try:
                await self._call(self.bot.send_photo, chat_id=user.id, photo=listing.image_url,
                                 caption=card_text(listing, a, max_len=1024, **texts), reply_markup=kb,
                                 disable_notification=silent)
                self.total_sent += 1
                return True
            except TelegramForbiddenError:
                await repo.mark_user_blocked_bot(user.id)
                return False
            except TelegramBadRequest as exc:
                log.info("Фото не отправилось (%s), шлю текстом", exc)
        ok = await self._send_text(user.id, card_text(listing, a, max_len=4000, **texts), kb,
                                   preview_url=listing.url, silent=silent)
        if ok:
            self.total_sent += 1
        return ok

    async def _send_overflow(self, user_id: int, search: Search, items: list[Item]) -> None:
        lines = [f"➕ Ещё {len(items)} новых в «{_esc(search.name)}»:"]
        lines += [f"• <a href=\"{_esc(it.url)}\">{_esc(it.title[:60])}</a> — {money(it.price)}" for it in items[:40]]
        rest = len(items) - 40
        if rest > 0:
            lines.append(f"…и ещё {rest} — смотрите «📋 Последние» в карточке отслеживания")
        await self._send_text(user_id, fit(lines, more="…"))

    async def _send_text(self, chat_id: int, text: str, kb: InlineKeyboardMarkup | None = None,
                         preview_url: str | None = None, silent: bool = False) -> bool:
        preview = (LinkPreviewOptions(url=preview_url, prefer_small_media=True, show_above_text=False)
                   if preview_url else LinkPreviewOptions(is_disabled=True))
        try:
            await self._call(self.bot.send_message, chat_id=chat_id, text=text, reply_markup=kb,
                             link_preview_options=preview, disable_notification=silent)
            return True
        except TelegramForbiddenError:
            await repo.mark_user_blocked_bot(chat_id)
        except TelegramBadRequest as exc:
            log.warning("Не удалось отправить сообщение %s: %s", chat_id, exc)
        return False

    async def _call(self, method, **kwargs):
        """Вызов Telegram с повторами. Связи нет совсем — запоминаем это, чтобы остальные сразу шли в очередь."""
        pauses = (0,) if self.tg_down else (2, 5, 0)
        for n, pause in enumerate(pauses, 1):
            try:
                out = await method(**kwargs)
                self._tg_down_until = None
                return out
            except TelegramRetryAfter as exc:
                if n == len(pauses):
                    raise
                await asyncio.sleep(exc.retry_after + 1)
            except (TelegramNetworkError, TelegramServerError):
                if n == len(pauses):
                    self._tg_down_until = datetime.now() + TG_DOWN
                    raise
                await asyncio.sleep(pause)
        raise AssertionError("недостижимо")

    # ------------------------------------------------------------ тихие часы

    async def flush_pending(self) -> None:
        hour = self.now_local().hour
        for user_id in await repo.users_with_pending():
            user = await repo.get_user(user_id)
            if user is None or in_quiet(hour, user.quiet_from, user.quiet_to):
                continue
            rows = await repo.list_pending(user_id)
            try:
                rows = await self._still_good(user, rows)
                if len(rows) <= 5:
                    await self._flush_cards(user, rows)
                elif rows:
                    await self._send_text(user_id, self._night_summary(rows))
                    await repo.delete_pending([r[0].id for r in rows])
            except Exception as exc:
                log.warning("Очередь пользователя %s не доставлена (%s) — повторю позже", user_id, exc)
                if self.tg_down:
                    return                               # остальным сейчас тоже не дойдёт

    async def _still_good(self, user: User, rows: list[tuple[Pending, Item, Search]]) -> list[Queued]:
        """Пока уведомления ждали, объявление могли скрыть, фильтры — поменять, а цена могла сходить вниз и вернуться.
        Что уже не подходит, не присылаем. Об одном объявлении — одно сообщение: цена в нём и так нынешняя."""
        judges: dict[int, Judge] = {}
        out, gone, seen = [], [], set()
        for p, item, search in rows:
            back = p.kind == "price" and p.old_price and item.price and item.price >= p.old_price
            if item.id in seen or back:
                gone.append(p.id)
                continue
            seen.add(item.id)
            if search.id not in judges:
                judges[search.id] = await Judge.build(search, user, self.settings, [i.item_id for _, i, _ in rows])
            judge = judges[search.id]
            v = judge.recheck(item)
            if v.ok or v.reason.startswith(MARKET_REASONS) or v.rule == "cheap":      # рынок за ночь сдвинулся — не повод молчать
                out.append((p, item, search, judge, v))
                continue
            gone.append(p.id)
            if not item.skip_reason and item.item_id not in judge.hidden:
                await repo.update_item(item.id, skip_reason=v.reason[:80], notified=False)
        if gone:
            await repo.delete_pending(gone)
        return out

    async def _flush_cards(self, user: User, rows: list[Queued]) -> None:
        for p, item, search, judge, v in rows:
            listing = repo.item_to_listing(item)
            await self._deliver(user, item, listing, search, v, kind=p.kind, old_price=p.old_price,
                                mute=judge.muted(listing, v), queued=True)
            await repo.delete_pending([p.id])

    @staticmethod
    def _night_summary(rows: list[Queued]) -> str:
        lines = [f"🌙 <b>Пока вы отдыхали</b> — {len(rows)} уведомлений:"]
        for p, item, search, *_ in rows[:60]:
            mark = {"price": "📉", "free": "🔓"}.get(p.kind, "🆕")
            lines.append(f"{mark} <a href=\"{_esc(item.url)}\">{_esc(item.title[:55])}</a> — {money(item.price)}"
                         f" <i>({_esc(search.name[:25])})</i>")
        return fit(lines, more="…остальное — «📋 Последние» в карточке отслеживания")

    # ------------------------------------------------------------ лучшее сейчас и сводка дня

    async def best_items(self, search: Search, user: User, limit: int = 5) -> list[tuple[Item, Listing, Verdict]]:
        """🏆 Лучшие объявления из текущей выдачи: прошли все фильтры, отсортированы по оценке."""
        items = await repo.current_items(search.id, limit=250, with_junk=True)       # пометки 🧹 проверяем заново
        judge = await Judge.build(search, user, self.settings, [i.item_id for i in items])
        rated = []
        for item in items:
            listing = repo.item_to_listing(item)
            v = judge.recheck(item)
            if v.ok and v.score:
                rated.append((item, listing, v))
        rated.sort(key=lambda x: -x[2].score.value)
        return rated[:limit]

    async def preview(self, search: Search, user: User) -> tuple[int, int, dict[str, int]]:
        """Сколько объявлений нынешней выдачи прошло бы через фильтры: (всего, прошло, причины отсева)."""
        items = await repo.current_items(search.id, hours=0.005, with_junk=True)
        judge = await Judge.build(search, user, self.settings, [i.item_id for i in items])
        passed = 0
        reasons: dict[str, int] = {}
        for item in items:
            v = judge.recheck(item)
            if v.ok:
                passed += 1
            else:
                reasons[v.reason] = reasons.get(v.reason, 0) + 1
        return len(items), passed, dict(sorted(reasons.items(), key=lambda x: -x[1]))

    async def digest_text(self, user: User) -> str:
        """Сводка за сутки: сколько пришло, сколько отсеяно, лучшие предложения дня."""
        since = repo.utcnow() - timedelta(hours=24)
        blocks: list[str] = []
        best: list[tuple[int, Item, Search]] = []
        sent = junk = 0
        for search in await repo.list_searches(user.id):
            if not search.is_active:
                continue
            fresh = await repo.items_since(search.id, since)
            rejected = [i for i in await repo.items_since(search.id, since, notified=False) if i.skip_reason]
            sent, junk = sent + len(fresh), junk + len(rejected)
            stats = compute_stats([s.price for s in await repo.market_samples(search.id)])
            blocks.append(f"• {_esc(search.name)}: новых <b>{len(fresh)}</b>"
                          + (f", отсеяно {len(rejected)}" if rejected else "")
                          + (f", медиана {money(stats.median)}" if stats else ""))
            judge = await Judge.build(search, user, self.settings, [i.item_id for i in fresh])
            for item in fresh:
                if item.item_id in judge.hidden:
                    continue
                v = judge.look(repo.item_to_listing(item))
                if v.score:
                    best.append((v.score.value, item, search))
        if not blocks:
            return ""
        lines = [f"📅 <b>Сводка за сутки</b>: новых {sent}, отсеяно {junk}\n", *blocks]
        best.sort(key=lambda x: -x[0])
        if best:
            lines.append("\n🏆 <b>Лучшее за день:</b>")
            for value, item, _ in best[:5]:
                lines.append(f"{value} · <a href=\"{_esc(item.url)}\">{_esc(item.title[:55])}</a> — {money(item.price)}")
        elif not sent:
            lines.append("\nНового за сутки не было. Если так каждый день — попробуйте расширить цену или город.")
        return fit(lines, more="…")

    async def send_digests(self) -> None:
        now = self.now_local()
        today = now.date().isoformat()
        for user in await repo.users_for_digest(now.hour, today):
            await repo.update_user(user.id, digest_last=today)
            try:
                text = await self.digest_text(user)
                if text:
                    await self._send_text(user.id, text)
            except Exception as exc:                     # сбой у одного — не повод оставить без сводки остальных
                log.warning("Сводка дня пользователю %s не доставлена (%s) — повторю позже", user.id, exc)
                await repo.update_user(user.id, digest_last=user.digest_last)

    # ------------------------------------------------------------ советы

    async def send_advice(self) -> None:
        """💡 Раз в день, днём: отслеживание молчит или заваливает — предложить поправку."""
        from .. import advisor
        from ..bot.keyboards import advice_kb
        now = self.now_local()
        if not ADVICE_HOURS[0] <= now.hour < ADVICE_HOURS[1]:
            return
        for user in await repo.users_awake():
            if self._advised.get(user.id) == now.date() or in_quiet(now.hour, user.quiet_from, user.quiet_to):
                continue
            self._advised[user.id] = now.date()
            found = await advisor.for_user(user, self.settings)
            if found:
                s, advice = found
                await self._send_text(user.id, f"💡 <b>«{_esc(s.name)}»: {_esc(advice.title[0].lower() + advice.title[1:])}</b>\n"
                                               f"{_esc(advice.text)}", advice_kb(s.id, advice), silent=True)

    # ------------------------------------------------------------ избранное: цена и снятие с публикации

    async def check_favorite(self) -> bool:
        """Проверяет одно давно не проверявшееся избранное. False — проверять нечего."""
        row = await repo.due_favorite(FAVORITE_EVERY)
        if row is None:
            return False
        fav, user = row
        site = sites.site_of(fav.url) or "avito"
        now = repo.utcnow()
        if self.deep_paused(site) or in_quiet(self.now_local().hour, user.quiet_from, user.quiet_to):
            await repo.update_favorite(fav.id, checked_at=now - FAVORITE_EVERY + timedelta(minutes=30))
            return False
        full: Listing | None = None
        try:
            full = await asyncio.wait_for(self.load_full(fav.url, patient=True), timeout=60)
            gone = bool(full and full.closed)
        except LookupError:
            gone = True
        except Exception as exc:
            if isinstance(exc, BlockedError):
                self._pause_deep(site)
            await repo.update_favorite(fav.id, checked_at=now - FAVORITE_EVERY + timedelta(hours=1))
            return True
        if gone:
            await self._send_text(user.id, f"⭐ <b>Снято с публикации</b>\n{self._fav_line(fav)}\n"
                                           "<i>Видимо, продано. Оставил в избранном с пометкой ⛔.</i>")
            await repo.update_favorite(fav.id, checked_at=now, gone=True)
            return True
        price = full.price if full else None
        if price and price != fav.price:
            await repo.add_price_point(fav.item_id, price)
        if price and fav.price and price < fav.price:
            await self._favorite_drop(user, fav, price)
        was = bool(fav.reserved)
        busy = was if full is None or full.reserved is None else full.reserved
        if busy != was:
            await repo.update_favorite(fav.id, reserved=busy)
            text = ("⏳ <b>Забронировано</b>\n{}\n<i>Если бронировали не вы, сделка ещё может сорваться — напишу, когда бронь снимут.</i>"
                    if busy else "🔓 <b>Бронь сняли</b> — снова можно купить\n{}")
            await self._send_text(user.id, text.format(self._fav_line(fav)), favorite_keyboard(fav.url, fav.id))
        await repo.update_favorite(fav.id, checked_at=now, price=price or fav.price)
        return True

    async def _favorite_drop(self, user: User, fav: Favorite, price: int) -> None:
        """⭐ Избранное подешевело — и, может быть, дошло до цены, которую ждали."""
        total = ""
        if fav.first_price and fav.price and fav.first_price > fav.price:
            total = f"\nС момента добавления: −{round((fav.first_price - price) / fav.first_price * 100)}%"
        drop = round((fav.price - price) / fav.price * 100) if fav.price else 0
        reached = bool(fav.target_price and price <= fav.target_price)
        head = (f"🎯 <b>Цена дошла до вашей цели</b> — {money(fav.target_price)}" if reached
                else f"⭐📉 <b>Избранное подешевело</b> на {drop}%")
        await self._send_text(user.id, f"{head}\n{self._fav_line(fav)}\n<s>{money(fav.price)}</s> → <b>{money(price)}</b>{total}",
                              favorite_keyboard(fav.url, fav.id))
        await repo.update_favorite(fav.id, price=price, checked_at=repo.utcnow(), **({"target_price": None} if reached else {}))

    async def send_reminders(self) -> None:
        """⏰ Напоминания о сделках. Время выбрал сам человек, поэтому тихие часы не мешают."""
        for fav, user in await repo.due_reminders(repo.utcnow()):
            text = f"⏰ <b>Вы просили напомнить</b>\n{self._fav_line(fav)} — {money(fav.price)}\n{stage_label(fav.stage)}"
            if fav.gone:
                text += "\n⛔ Уже снято с публикации"
            if fav.note:
                text += f"\n📝 {_esc(fav.note[:500])}"
            await self._send_text(user.id, text, favorite_keyboard(fav.url, fav.id))
            await repo.update_favorite(fav.id, remind_at=None)          # не ушло — останется и повторится через минуту

    @staticmethod
    def _fav_line(fav: Favorite) -> str:
        return f"<a href=\"{_esc(fav.url)}\">{_esc(fav.title[:80])}</a>"

    # ------------------------------------------------------------ страница объявления

    async def load_full(self, url: str, patient: bool = False) -> Listing | None:
        html = await self.fetcher.get(url, patient=patient)
        return await sites.read_item(sites.site_of(url) or "avito", html, url)


def _esc(text: str) -> str:
    from html import escape
    return escape(text or "", quote=True)
