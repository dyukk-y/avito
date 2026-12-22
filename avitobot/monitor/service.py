"""Фоновый мониторинг: планировщик проверок, отбор новых объявлений, отправка уведомлений."""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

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
from ..avito.parser import BlockedError, Listing
from ..bot.cards import card_keyboard, card_text, favorite_keyboard, money
from ..config import Settings
from ..db import repo
from ..db.models import Favorite, Item, Search, User
from ..prefs import dump_rules, search_query, search_rules
from .judge import JUNK_MARK, NO_WORDS, PRICE_REASONS, Judge, Verdict, merge_full

log = logging.getLogger(__name__)

MAX_CARDS_PER_CHECK = 10   # больше — пришлём сводкой, чтобы не заспамить
MAX_PAGES = 3              # если новых столько, что первая страница новая целиком, — смотрим следующие
DEEP_LIMIT = {"avito": 4, "drom": 8}        # сколько объявлений открывать за одну проверку
DEEP_PAUSE = timedelta(minutes=30)          # сайт ограничил доступ — временно обходимся карточками
FAVORITE_EVERY = timedelta(hours=6)
STOP_AFTER_404 = 3


def in_quiet(hour: int, start: int | None, end: int | None) -> bool:
    if start is None or end is None or start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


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
                    self._spawn(self._minute_jobs())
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
        for job in (self.flush_pending, self.send_digests):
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
                await self.check(search)
        except Exception:
            log.exception("Сбой проверки поиска %s", search.id)
        finally:
            self._running.discard(search.id)

    def is_checking(self, search_id: int) -> bool:
        return search_id in self._running

    async def check_now(self, search_id: int, quiet: bool = False) -> CheckResult:
        """Проверка по кнопке «🔄 Проверить сейчас»."""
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
        now = repo.utcnow()
        site = search.site or "avito"
        try:
            html = await self.fetcher.get(search.url, use_cache=not manual)
            listings = sites.parse_search(site, html)
        except LookupError as exc:
            return await self._on_not_found(search, exc, now, quiet)
        except Exception as exc:
            return await self._on_error(search, exc, now)

        if not listings and not sites.has_cards_marker(site, html):
            # пустая выдача бывает и на законных основаниях, но без единой карточки это скорее смена вёрстки
            log.info("Поиск %s: карточек не найдено (размер страницы %d)", search.id, len(html))

        # пока грузилась страница, пользователь мог изменить или удалить отслеживание
        url = search.url
        current = await repo.get_search(search.id)
        if current is None or current.url != url:
            return CheckResult(ok=False, error="отслеживание изменено во время проверки")
        search = current
        user = await repo.get_user(search.user_id)
        if user is None:
            return CheckResult(ok=False, error="нет пользователя")
        if not search.initialized:
            return await self._first_run(search, user, listings, now, quiet)

        known = await repo.known_items(search.id, [l.item_id for l in listings])
        listings = await self._more_pages(search, listings, known)
        fresh = [l for l in listings if l.item_id not in known]
        result = CheckResult(ok=True, total=len(listings), new=len(fresh))

        judge = await Judge.build(search, user, self.settings, [l.item_id for l in listings])
        judge.learn_prices(fresh)
        if judge.rules:
            judge.ctx.seen_fp = await repo.fp_seen(search.id, [fingerprint(l) for l in fresh])
            judge.ctx.elsewhere = await repo.notified_elsewhere(user.id, [l.item_id for l in fresh], search.id)

        passed: list[tuple[Listing, Verdict]] = []
        rejected: list[tuple[Listing, Verdict]] = []
        for l in fresh:
            v = judge.judge(l, check_words=not judge.defer_words)
            judge.ctx.seen_fp.add(fingerprint(l))   # два одинаковых объявления в одной выдаче — второе считаем повтором
            (passed if v.ok else rejected).append((l, v))
        await self._save_rejected(search, rejected, result)

        # Лучшие — первыми: их раньше проверим целиком и раньше пришлём
        passed.sort(key=lambda x: -(x[1].score.value if x[1].score else 0))
        in_quiet_now = in_quiet(self.now_local().hour, user.quiet_from, user.quiet_to)
        mute = bool(search.silent or judge.prefs["silent"])
        overflow: list[Item] = []
        sent_or_queued = 0
        for listing, verdict in passed:
            listing, verdict = await self._deep_check(judge, listing, verdict, result)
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
                if await self._deliver(user, item, listing, search, verdict, mute=mute):
                    result.sent += 1
            else:
                overflow.append(item)
        if overflow:
            try:
                await self._send_overflow(user.id, search, overflow)
            except Exception as exc:
                log.warning("Сводка по поиску %s не доставлена (%s) — повторю позже", search.id, exc)
                for item in overflow:
                    await repo.add_pending(user.id, item.id, "new")

        await self._price_drops(judge, listings, known, result, in_quiet_now, mute)
        await repo.touch_items(search.id, [l.item_id for l in listings])      # одна отметка времени на всю выдачу
        junk = sum(n for r, n in result.skipped.items() if r.startswith(JUNK_MARK))
        await repo.finish_check(search.id, url, found=sent_or_queued, junk=junk,
                                **self._ok_fields(search, now, len(listings), 0))
        if sent_or_queued or result.price_drops:
            log.info("Поиск %s «%s»: новых %d, отправлено %d, снижений цены %d, проверено целиком %d, отсеяно %s",
                     search.id, search.name, sent_or_queued, result.sent, result.price_drops, result.deep, result.skipped)
        return result

    async def _save_rejected(self, search: Search, rejected: list[tuple[Listing, Verdict]], result: CheckResult) -> None:
        for _, v in rejected:
            label = "стоп-слова" if v.reason.startswith("стоп-слово") else v.reason
            result.skipped[label] = result.skipped.get(label, 0) + 1
        await repo.add_items(search.id, [l for l, _ in rejected], notified=False,
                             reasons={l.item_id: v.reason for l, v in rejected})

    async def _first_run(self, search: Search, user: User, listings: list[Listing], now: datetime,
                         quiet: bool) -> CheckResult:
        """Запоминаем текущую выдачу — и сразу размечаем в ней шлак, чтобы цены и «🏆 Лучшее» считались честно."""
        result = CheckResult(ok=True, total=len(listings), first_run=True)
        known = await repo.known_items(search.id, [l.item_id for l in listings])
        fresh = [l for l in listings if l.item_id not in known]
        result.new = len(fresh)
        note = await self._relevance_guard(search, user, listings)
        if note:
            result.notes.append(note)
            search = await repo.get_search(search.id) or search
        judge = await Judge.build(search, user, self.settings, [l.item_id for l in listings])
        judge.learn_prices(fresh)
        good, junk = [], []
        for l in fresh:
            v = judge.judge(l, check_words=False, check_age=False)
            judge.ctx.seen_fp.add(fingerprint(l))
            (junk if v.reason.startswith(JUNK_MARK) else good).append((l, v))
        await repo.add_items(search.id, [l for l, _ in good], notified=False)
        await self._save_rejected(search, junk, result)
        await repo.touch_items(search.id, list(known))       # уже знакомые по прежней ссылке — тоже часть новой выдачи
        await repo.finish_check(search.id, search.url, junk=len(junk), initialized=True,
                                **self._ok_fields(search, now, len(listings), 0))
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
                         "возможно, сайт показал проверку. Бот попробует снова.")
            if note:
                text += f"\n\n{note}"
            await self._send_text(search.user_id, text)
        return result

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
                html = await self.fetcher.get(sites.page_url(search.site or "avito", search.url, page), use_cache=False)
                extra = sites.parse_search(search.site or "avito", html)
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
                full = merge_full(l, await asyncio.wait_for(self.load_full(l.url), timeout=60))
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

    # ------------------------------------------------------------ снижение цены

    async def _price_drops(self, judge: Judge, listings: list[Listing], known: dict[str, Item], result: CheckResult,
                           in_quiet_now: bool, mute: bool) -> None:
        """Считаем от последней цены, о которой знает пользователь: пять раз по −2% — это тоже −10%."""
        drop_min = int(judge.prefs["drop"]) / 100
        for l in listings:
            old = known.get(l.item_id)
            if not old or l.price is None or l.price == old.price:
                continue
            base = old.base_price or old.price
            if old.price and l.price < old.price and old.skip_reason.startswith(PRICE_REASONS):
                # раньше не подходило только по цене, а теперь — подходит: для пользователя это новое объявление
                v = judge.judge(l, repeat=True, check_words=not judge.defer_words, check_age=False)
                if v.ok:
                    await repo.update_item(old.id, price=l.price, base_price=l.price, skip_reason="", notified=True)
                    result.price_drops += 1
                    if in_quiet_now:
                        await repo.add_pending(judge.user.id, old.id, "price", old.price)
                    else:
                        await self._deliver(judge.user, old, l, judge.search, v, kind="price", old_price=old.price, mute=mute)
                    continue
            if (drop_min > 0 and base and l.price < base and (base - l.price) / base >= drop_min
                    and not old.skip_reason.startswith(JUNK_MARK)):
                v = judge.judge(l, repeat=True, check_words=not judge.defer_words, check_age=False)
                if v.ok:
                    await repo.update_item_price(old.id, l.price, base_price=l.price)
                    result.price_drops += 1
                    if in_quiet_now:
                        await repo.add_pending(judge.user.id, old.id, "price", base)
                    else:
                        await self._deliver(judge.user, old, l, judge.search, v, kind="price", old_price=base, mute=mute)
                    continue
            await repo.update_item_price(old.id, l.price, base_price=None if base else l.price)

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

    def _ok_fields(self, search: Search, now: datetime, count: int, streak: int) -> dict:
        jitter = random.uniform(0.85, 1.2)
        return dict(checks=Search.checks + 1, last_check_at=now, last_ok_at=now, last_error="",
                    error_streak=streak, last_count=count,
                    next_check_at=now + timedelta(seconds=int(search.interval * jitter)))

    async def _on_not_found(self, search: Search, exc: Exception, now: datetime, quiet: bool) -> CheckResult:
        """404. У работавшего отслеживания это бывает и случайно, поэтому останавливаем не с первого раза."""
        seen = search.error_streak + 1 if "404" in (search.last_error or "") else 1
        if search.initialized and seen < STOP_AFTER_404:
            return await self._on_error(search, exc, now, streak=seen)
        await repo.update_search(search.id, is_active=False, last_error=str(exc), last_check_at=now)
        if not quiet:
            await self._send_text(search.user_id, f"⛔ Отслеживание «{_esc(search.name)}» остановлено: {_esc(str(exc))}. "
                                                  "Проверьте параметры в разделе «🔎 Мои отслеживания».")
        return CheckResult(ok=False, error=str(exc))

    async def _on_error(self, search: Search, exc: Exception, now: datetime,
                        streak: int | None = None) -> CheckResult:
        streak = streak or search.error_streak + 1
        reason = str(exc) or type(exc).__name__
        if isinstance(exc, BlockedError):
            reason = f"{'Дром' if search.site == 'drom' else 'Авито'} ограничил доступ ({exc})"
        # экспоненциальная пауза: интервал × 2^n, но не больше часа
        delay = min(search.interval * 2 ** min(streak - 1, 4), 3600)
        await repo.update_search(search.id, error_streak=streak, last_error=reason[:500], checks=Search.checks + 1,
                                 last_check_at=now, next_check_at=now + timedelta(seconds=int(delay)))
        log.warning("Поиск %s: ошибка #%d — %s; следующая попытка через %d c", search.id, streak, reason, delay)
        if streak in (5, 20):
            await self._send_text(search.user_id,
                                  f"⚠️ Поиск «{_esc(search.name)}» не удаётся проверить уже {streak} раз подряд.\n"
                                  f"Причина: {_esc(reason)}\n\n"
                                  "Бот продолжит попытки сам. Если так и будет — нужны качественные прокси "
                                  "(мобильные/резидентские РФ): ⚙️ Настройки → 🛠 Администрирование → 🌐 Прокси.")
        return CheckResult(ok=False, error=reason)

    # ------------------------------------------------------------ отправка

    async def _deliver(self, user: User, item: Item, listing: Listing, search: Search, v: Verdict, kind: str = "new",
                       old_price: int | None = None, mute: bool | None = None) -> bool:
        """Отправка, которая не теряет объявления: не вышло (сеть, перезапуск) — в очередь, уйдёт через минуту."""
        try:
            return await self.send_card(user, item, listing, search, v.market, kind, old_price, mute, v.score)
        except asyncio.CancelledError:
            await repo.add_pending(user.id, item.id, kind, old_price)
            raise
        except Exception as exc:
            log.warning("Карточка %s не доставлена (%s) — повторю позже", item.item_id, exc)
            await repo.add_pending(user.id, item.id, kind, old_price)
            return False

    async def send_card(self, user: User, item: Item, listing: Listing, search: Search,
                        market: Market | None, kind: str = "new", old_price: int | None = None,
                        mute: bool | None = None, score: Score | None = None) -> bool:
        from ..analysis.text import analyze
        a = analyze(listing, search.url or listing.url, market.stats.median if market and market.similar else None)
        kb = card_keyboard(item.id, listing.url)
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
        for it in items[:25]:
            lines.append(f"• <a href=\"{_esc(it.url)}\">{_esc(it.title[:60])}</a> — {money(it.price)}")
        await self._send_text(user_id, "\n".join(lines))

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
        for pause in (2, 5):
            try:
                return await method(**kwargs)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except (TelegramNetworkError, TelegramServerError):
                await asyncio.sleep(pause)
        return await method(**kwargs)

    # ------------------------------------------------------------ тихие часы

    async def flush_pending(self) -> None:
        hour = self.now_local().hour
        for user_id in await repo.users_with_pending():
            user = await repo.get_user(user_id)
            if user is None or in_quiet(hour, user.quiet_from, user.quiet_to):
                continue
            rows = await repo.pop_pending(user_id)
            if not rows:
                continue
            if len(rows) <= 5:
                judges: dict[int, Judge] = {}
                for p, item, search in rows:
                    if search.id not in judges:
                        judges[search.id] = await Judge.build(search, user, self.settings)
                    listing = repo.item_to_listing(item)
                    await self._deliver(user, item, listing, search, judges[search.id].look(listing), kind=p.kind,
                                        old_price=p.old_price)
                continue
            lines = [f"🌙 <b>Пока вы отдыхали</b> — {len(rows)} уведомлений:"]
            for p, item, search in rows[:40]:
                mark = "📉" if p.kind == "price" else "🆕"
                lines.append(f"{mark} <a href=\"{_esc(item.url)}\">{_esc(item.title[:55])}</a> — {money(item.price)}"
                             f" <i>({_esc(search.name[:25])})</i>")
            if len(rows) > 40:
                lines.append(f"…и ещё {len(rows) - 40}")
            try:
                await self._send_text(user_id, "\n".join(lines))
            except Exception as exc:
                log.warning("Сводка пользователю %s не доставлена (%s) — повторю позже", user_id, exc)
                for p, item, _ in rows:
                    await repo.add_pending(user_id, item.id, p.kind, p.old_price)

    # ------------------------------------------------------------ лучшее сейчас и сводка дня

    async def best_items(self, search: Search, user: User, limit: int = 5) -> list[tuple[Item, Listing, Verdict]]:
        """🏆 Лучшие объявления из текущей выдачи: прошли все фильтры, отсортированы по оценке."""
        items = await repo.current_items(search.id)
        judge = await Judge.build(search, user, self.settings, [i.item_id for i in items])
        rated = []
        for item in items:
            listing = repo.item_to_listing(item)
            v = judge.judge(listing, repeat=True, check_words=not judge.defer_words, check_age=False)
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
            v = judge.judge(repo.item_to_listing(item), repeat=True, check_words=not judge.defer_words, check_age=False)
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
        return "\n".join(lines)[:4000]

    async def send_digests(self) -> None:
        now = self.now_local()
        today = now.date().isoformat()
        for user in await repo.users_for_digest(now.hour, today):
            await repo.update_user(user.id, digest_last=today)
            text = await self.digest_text(user)
            if text:
                await self._send_text(user.id, text)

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
            full = await asyncio.wait_for(self.load_full(fav.url), timeout=60)
            gone = bool(full and full.closed)
        except LookupError:
            gone = True
        except Exception as exc:
            if isinstance(exc, BlockedError):
                self._pause_deep(site)
            await repo.update_favorite(fav.id, checked_at=now - FAVORITE_EVERY + timedelta(hours=1))
            return True
        if gone:
            await repo.update_favorite(fav.id, checked_at=now, gone=True)
            await self._send_text(user.id, f"⭐ <b>Снято с публикации</b>\n{self._fav_line(fav)}\n"
                                           "<i>Видимо, продано. Оставил в избранном с пометкой ⛔.</i>")
            return True
        price = full.price if full else None
        if price and fav.price and price < fav.price:
            total = ""
            if fav.first_price and fav.first_price > fav.price:
                total = f"\nС момента добавления: −{round((fav.first_price - price) / fav.first_price * 100)}%"
            drop = round((fav.price - price) / fav.price * 100)
            await self._send_text(user.id, f"⭐📉 <b>Избранное подешевело</b> на {drop}%\n{self._fav_line(fav)}\n"
                                           f"<s>{money(fav.price)}</s> → <b>{money(price)}</b>{total}",
                                  favorite_keyboard(fav.url))
        await repo.update_favorite(fav.id, checked_at=now, price=price or fav.price)
        return True

    @staticmethod
    def _fav_line(fav: Favorite) -> str:
        return f"<a href=\"{_esc(fav.url)}\">{_esc(fav.title[:80])}</a>"

    # ------------------------------------------------------------ страница объявления

    async def load_full(self, url: str) -> Listing | None:
        html = await self.fetcher.get(url)
        return sites.parse_item(sites.site_of(url) or "avito", html, url)


def _esc(text: str) -> str:
    from html import escape
    return escape(text or "", quote=True)
