"""Фоновый мониторинг: планировщик проверок, отбор новых объявлений, отправка уведомлений."""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, LinkPreviewOptions

from .. import sites
from ..analysis.cars import passes_car_filters
from ..analysis.junk import JunkContext, fingerprint, junk_reason, query_tokens, relevance_miss
from ..analysis.price import PriceStats, compute_stats
from ..analysis.text import analyze
from ..avito.fetcher import Fetcher
from ..avito.parser import BlockedError, Listing, parse_age
from ..bot.cards import card_keyboard, card_text, money
from ..config import Settings
from ..db import repo
from ..db.models import Item, Search, User
from ..prefs import dump_rules, search_is_auto, search_query, search_rules, site_prefs
from .filters import parse_words, passes

log = logging.getLogger(__name__)

MAX_CARDS_PER_CHECK = 10   # больше — пришлём сводкой, чтобы не заспамить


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
        for t in list(self._bg):
            t.cancel()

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
                    task = asyncio.create_task(self._guarded_check(search))
                    self._bg.add(task)
                    task.add_done_callback(self._bg.discard)
                if datetime.now() - last_flush > timedelta(minutes=1):
                    last_flush = datetime.now()
                    await self.flush_pending()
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
        try:
            html = await self.fetcher.get(search.url, use_cache=not manual)
            listings = sites.parse_search(search.site or "avito", html)
        except LookupError as exc:
            await repo.update_search(search.id, is_active=False, last_error=str(exc), last_check_at=now)
            if not quiet:
                await self._send_text(search.user_id, f"⛔ Поиск «{_esc(search.name)}» остановлен: {_esc(str(exc))}. "
                                                      "Проверьте параметры в разделе «🔎 Мои отслеживания».")
            return CheckResult(ok=False, error=str(exc))
        except Exception as exc:
            return await self._on_error(search, exc, now)

        if not listings and not sites.has_cards_marker(search.site or "avito", html):
            # пустая выдача бывает и на законных основаниях, но без единой карточки это скорее смена вёрстки
            log.info("Поиск %s: карточек не найдено (размер страницы %d)", search.id, len(html))

        user = await repo.get_user(search.user_id)
        if user is None:
            return CheckResult(ok=False, error="нет пользователя")

        ids = [l.item_id for l in listings]
        known = await repo.known_items(search.id, ids)
        fresh = [l for l in listings if l.item_id not in known]
        result = CheckResult(ok=True, total=len(listings), new=len(fresh), first_run=not search.initialized)

        if not search.initialized:
            await repo.add_items(search.id, fresh, notified=False)
            await repo.update_search(search.id, initialized=True, **self._ok_fields(search, now, len(listings), 0))
            stats = compute_stats([l.price for l in listings if l.price])
            text = (f"✅ <b>{_esc(search.name)}</b>: запомнил {len(listings)} объявлений в выдаче.\n"
                    f"Дальше присылаю только <b>новые</b> — проверка каждые {search.interval // 60} мин.")
            if stats:
                text += (f"\n📊 Цены сейчас: обычно {money(stats.low)} – {money(stats.high)}, "
                         f"медиана {money(stats.median)}")
            if not listings:
                text += ("\n\n⚠️ В выдаче не нашлось ни одного объявления. Если на сайте они есть — "
                         "возможно, сайт показал проверку. Бот попробует снова.")
            note = await self._relevance_guard(search, user, listings)
            if note:
                result.notes.append(note)
                text += f"\n\n{note}"
            if not quiet:
                await self._send_text(search.user_id, text)
            return result

        prefs = site_prefs(user, search.site or "avito", self.settings)
        stats = compute_stats(await repo.recent_prices(search.id) + [l.price for l in fresh if l.price])
        include = parse_words(search.include_words)
        exclude = parse_words(search.exclude_words) + [w for w in parse_words(prefs["stop"])
                                                         if w not in parse_words(search.exclude_words)]
        car_flt = _json(search.car_filters)
        hidden = await repo.hidden_ids(user.id, ids)
        max_age = timedelta(hours=int(prefs["max_age"]))
        rules = search_rules(search, user, self.settings)
        ctx = JunkContext(site=search.site or "avito", query=search_query(search), is_auto=search_is_auto(search),
                          median=stats.median if stats else None)
        if rules:
            ctx.seen_fp = await repo.fp_seen(search.id, [fingerprint(l) for l in fresh])
            ctx.elsewhere = await repo.notified_elsewhere(user.id, [l.item_id for l in fresh], search.id)

        to_notify: list[Listing] = []
        silent: list[Listing] = []
        reasons: dict[str, str] = {}
        junk_count = 0
        for l in fresh:
            reason = self._skip_reason(l, search, include, exclude, hidden, stats, max_age, car_flt)
            if not reason:
                reason = junk_reason(l, rules, ctx)
                if reason:
                    junk_count += 1
                    reason = f"🧹 {reason}"
            ctx.seen_fp.add(fingerprint(l))   # два одинаковых объявления в одной выдаче — второе считаем повтором
            if reason:
                result.skipped[reason] = result.skipped.get(reason, 0) + 1
                reasons[l.item_id] = reason
                silent.append(l)
            else:
                to_notify.append(l)

        await repo.add_items(search.id, silent, notified=False, reasons=reasons)
        saved = await repo.add_items(search.id, to_notify, notified=True)

        quiet = in_quiet(self.now_local().hour, user.quiet_from, user.quiet_to)
        mute = bool(search.silent or prefs["silent"])
        overflow: list[Item] = []
        for idx, (item, listing) in enumerate(zip(saved, to_notify, strict=True)):
            if quiet:
                await repo.add_pending(user.id, item.id, "new")
            elif idx < MAX_CARDS_PER_CHECK:
                if await self.send_card(user, item, listing, search, stats, kind="new", mute=mute):
                    result.sent += 1
            else:
                overflow.append(item)
        if overflow:
            await self._send_overflow(user.id, search, overflow)

        # снижение цены у уже известных объявлений (порог — в настройках площадки)
        drop_min = int(prefs["drop"]) / 100
        if drop_min > 0:
            for l in listings:
                old = known.get(l.item_id)
                if not old or old.price is None or l.price is None or l.price == old.price:
                    continue
                await repo.update_item_price(old.id, l.price)
                if l.price < old.price and l.item_id not in hidden and not old.skip_reason.startswith("🧹") and passes(
                        l, search.min_price, search.max_price, include, exclude)[0] and passes_car_filters(l, car_flt)[0]:
                    drop = (old.price - l.price) / old.price
                    if drop >= drop_min:
                        result.price_drops += 1
                        if quiet:
                            await repo.add_pending(user.id, old.id, "price", old.price)
                        else:
                            await self.send_card(user, old, l, search, stats, kind="price", old_price=old.price,
                                                 mute=mute)
        else:
            for l in listings:
                old = known.get(l.item_id)
                if old and l.price is not None and old.price != l.price:
                    await repo.update_item_price(old.id, l.price)
        if junk_count:
            await repo.update_search(search.id, junk_total=(search.junk_total or 0) + junk_count)
        await repo.touch_items(search.id, [i for i in ids if i in known])
        await repo.update_search(search.id, found=search.found + len(to_notify),
                                 **self._ok_fields(search, now, len(listings), 0))
        if to_notify or result.price_drops:
            log.info("Поиск %s «%s»: новых %d, отправлено %d, снижений цены %d, отсеяно %s",
                     search.id, search.name, len(to_notify), result.sent, result.price_drops, result.skipped)
        return result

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
        await repo.update_search(search.id, junk=dump_rules(rules - {"relevance"}))
        return ("🎯 В названиях объявлений этой выдачи редко встречаются слова вашего запроса, поэтому правило "
                "«не по запросу» для этого отслеживания выключено — иначе оно отсеяло бы почти всё.")

    def _skip_reason(self, l: Listing, search: Search, include: list[str], exclude: list[str], hidden: set[str],
                     stats: PriceStats | None, max_age: timedelta, car_flt: dict | None = None) -> str:
        if l.item_id in hidden:
            return "скрыто"
        ok, why = passes(l, search.min_price, search.max_price, include, exclude)
        if not ok:
            return why if not why.startswith("стоп-слово") else "стоп-слова"
        ok, why = passes_car_filters(l, car_flt or {})
        if not ok:
            return why
        age = parse_age(l.date_text, datetime.now(self.settings.tz).replace(tzinfo=None))
        if age is not None and age > max_age:
            return "старое (поднятое/VIP)"
        if search.below_market and stats and l.price:
            diff, _ = stats.verdict(l.price)
            if diff is None or diff > -search.below_market:
                return "не дешевле рынка"
        return ""

    def _ok_fields(self, search: Search, now: datetime, count: int, streak: int) -> dict:
        jitter = random.uniform(0.85, 1.2)
        return dict(checks=search.checks + 1, last_check_at=now, last_ok_at=now, last_error="",
                    error_streak=streak, last_count=count,
                    next_check_at=now + timedelta(seconds=int(search.interval * jitter)))

    async def _on_error(self, search: Search, exc: Exception, now: datetime) -> CheckResult:
        streak = search.error_streak + 1
        reason = str(exc) or type(exc).__name__
        if isinstance(exc, BlockedError):
            reason = f"{'Дром' if search.site == 'drom' else 'Авито'} ограничил доступ ({exc})"
        # экспоненциальная пауза: интервал × 2^n, но не больше часа
        delay = min(search.interval * 2 ** min(streak - 1, 4), 3600)
        await repo.update_search(search.id, error_streak=streak, last_error=reason[:500], checks=search.checks + 1,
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

    async def send_card(self, user: User, item: Item, listing: Listing, search: Search,
                        stats: PriceStats | None, kind: str = "new", old_price: int | None = None,
                        mute: bool | None = None) -> bool:
        a = analyze(listing, search.url, stats.median if stats else None)
        kb = card_keyboard(item.id, listing.url)
        silent = bool(search.silent) if mute is None else mute
        if user.show_photos and listing.image_url:
            caption = card_text(listing, a, search.name, stats, kind, old_price, max_len=1024)
            try:
                await self._call(self.bot.send_photo, chat_id=user.id, photo=listing.image_url,
                                 caption=caption, reply_markup=kb, disable_notification=silent)
                self.total_sent += 1
                return True
            except TelegramForbiddenError:
                await repo.mark_user_blocked_bot(user.id)
                return False
            except TelegramBadRequest as exc:
                log.info("Фото не отправилось (%s), шлю текстом", exc)
        text = card_text(listing, a, search.name, stats, kind, old_price, max_len=4000)
        ok = await self._send_text(user.id, text, kb, preview_url=listing.url, silent=silent)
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
        for _ in range(3):
            try:
                return await method(**kwargs)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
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
                for p, item, search in rows:
                    listing = repo.item_to_listing(item)
                    stats = compute_stats(await repo.recent_prices(search.id))
                    await self.send_card(user, item, listing, search, stats, kind=p.kind, old_price=p.old_price)
                continue
            lines = [f"🌙 <b>Пока вы отдыхали</b> — {len(rows)} уведомлений:"]
            for p, item, search in rows[:40]:
                mark = "📉" if p.kind == "price" else "🆕"
                lines.append(f"{mark} <a href=\"{_esc(item.url)}\">{_esc(item.title[:55])}</a> — {money(item.price)}"
                             f" <i>({_esc(search.name[:25])})</i>")
            if len(rows) > 40:
                lines.append(f"…и ещё {len(rows) - 40}")
            await self._send_text(user_id, "\n".join(lines))

    # ------------------------------------------------------------ страница объявления

    async def load_full(self, url: str) -> Listing | None:
        html = await self.fetcher.get(url)
        return sites.parse_item(sites.site_of(url) or "avito", html, url)


def _json(raw: str | None) -> dict:
    import json
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _esc(text: str) -> str:
    from html import escape
    return escape(text or "", quote=True)
