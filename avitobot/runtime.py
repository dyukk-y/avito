"""Настройки, которые меняются прямо в боте (хранятся в базе, переменные окружения — только значения по умолчанию).

Владелец: первый, кто написал боту /start (если ADMIN_IDS не задан). Он настраивает всё остальное кнопками.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import quote, unquote

from .config import Settings
from .db import repo


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.on_proxies_changed = None   # колбэк: обновить пул прокси в загрузчике
        self.on_mode_changed = None
        self.on_owner = None             # колбэк: запомнить владельца и на стороне Telegram
        self.expected_owner = ""         # отпечаток прежнего владельца, если база пропала (см. vault.py)
        self._defaults()

    def _defaults(self) -> None:
        settings = self.settings
        self.owner_id: int | None = None
        self.admins: set[int] = set(settings.admin_ids)
        self.is_private: bool = True     # бот всегда закрытый: только владелец, админы и приглашённые
        self.proxies: list[str] = list(settings.proxies)
        self.fetch_mode: str = settings.FETCH_MODE
        self.min_interval: int = settings.MIN_INTERVAL
        self.max_searches: int = settings.MAX_SEARCHES_PER_USER
        self.invites: dict[str, int] = {}    # одноразовые приглашения: код → срок действия (unix time)
        self.banned: set[int] = set()        # отклонённые: бот их полностью игнорирует

    async def load(self) -> None:
        kv = await repo.kv_all()
        if kv.get("owner_id", "").isdigit():
            self.owner_id = int(kv["owner_id"])
            self.admins.add(self.owner_id)
        if "admins" in kv:
            self.admins |= {int(x) for x in json.loads(kv["admins"])}
        if "proxies" in kv:
            self.proxies = json.loads(kv["proxies"])
        if kv.get("fetch_mode") in {"auto", "http", "browser"}:
            self.fetch_mode = kv["fetch_mode"]
        if kv.get("min_interval", "").isdigit():
            self.min_interval = int(kv["min_interval"])
        if kv.get("max_searches", "").isdigit():
            self.max_searches = int(kv["max_searches"])
        if "invites" in kv:
            self.invites = {k: int(v) for k, v in json.loads(kv["invites"]).items()}
        if "banned" in kv:
            self.banned = {int(x) for x in json.loads(kv["banned"])}

    async def reload(self) -> None:
        """База сменилась под ногами (восстановили из копии): всё читаем заново."""
        self._defaults()
        await self.load()
        if self.on_proxies_changed:
            self.on_proxies_changed(self.proxies)
        if self.on_mode_changed:
            self.on_mode_changed(self.fetch_mode)

    # ------------------------------------------------------------ владелец и доступ

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admins

    @property
    def has_owner(self) -> bool:
        return self.owner_id is not None or bool(self.settings.admin_ids)

    @property
    def home_chat(self) -> int | None:
        """Кому бот пишет о себе самом: владельцу, а если его назначили через ADMIN_IDS — первому из списка."""
        return self.owner_id or min(self.settings.admin_ids, default=None)

    def fingerprint(self, user_id: int) -> str:
        return hmac.new(self.settings.BOT_TOKEN.encode(), str(user_id).encode(), hashlib.sha256).hexdigest()[:16]

    def may_own(self, user_id: int) -> bool:
        """Базы нет, но бот уже кому-то принадлежал: владельцем станет только тот же человек."""
        return not self.expected_owner or hmac.compare_digest(self.expected_owner, self.fingerprint(user_id))

    async def claim_owner(self, user_id: int) -> None:
        self.owner_id = user_id
        self.admins.add(user_id)
        await repo.kv_set("owner_id", str(user_id))
        if self.on_owner:
            await self.on_owner(user_id)

    async def set_admin(self, user_id: int, value: bool) -> None:
        if value:
            self.admins.add(user_id)
        elif user_id != self.owner_id and user_id not in self.settings.admin_ids:
            self.admins.discard(user_id)
        await repo.kv_set("admins", json.dumps(sorted(self.admins - set(self.settings.admin_ids))))

    # ------------------------------------------------------------ приглашения и бан

    INVITE_TTL = 7 * 24 * 3600

    def active_invites(self) -> dict[str, int]:
        now = int(time.time())
        return {c: exp for c, exp in self.invites.items() if exp > now}

    async def _save_invites(self) -> None:
        self.invites = self.active_invites()
        await repo.kv_set("invites", json.dumps(self.invites))

    async def new_invite(self) -> str:
        """Одноразовая ссылка: срабатывает для одного человека и живёт 7 дней."""
        code = secrets.token_urlsafe(9)
        self.invites[code] = int(time.time()) + self.INVITE_TTL
        await self._save_invites()
        return code

    async def use_invite(self, code: str) -> bool:
        if code not in self.active_invites():
            return False
        self.invites.pop(code, None)
        await self._save_invites()
        return True

    async def revoke_invites(self) -> None:
        self.invites = {}
        await self._save_invites()

    async def set_banned(self, user_id: int, value: bool) -> None:
        if value and (user_id == self.owner_id or user_id in self.settings.admin_ids):
            return
        (self.banned.add if value else self.banned.discard)(user_id)
        if value:
            self.admins.discard(user_id)
        await repo.kv_set("banned", json.dumps(sorted(self.banned)))

    # ------------------------------------------------------------ загрузка страниц

    async def set_proxies(self, proxies: list[str]) -> None:
        self.proxies = proxies
        await repo.kv_set("proxies", json.dumps(proxies))
        if self.on_proxies_changed:
            self.on_proxies_changed(proxies)

    async def set_fetch_mode(self, mode: str) -> None:
        self.fetch_mode = mode
        await repo.kv_set("fetch_mode", mode)
        if self.on_mode_changed:
            self.on_mode_changed(mode)

    async def set_limit(self, key: str, value: int) -> None:
        setattr(self, key, value)
        await repo.kv_set(key, str(value))


_SCHEMES = {"http", "https", "socks5", "socks5h", "socks4"}
_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]{1,}|localhost", re.I)


def _proxy(line: str) -> str | None:
    scheme, sep, rest = line.partition("://")
    if not sep:
        scheme, rest = "http", line
    scheme, rest = scheme.lower(), rest.strip().rstrip("/")
    auth, _, addr = rest.rpartition("@")
    parts = addr.split(":")
    if not auth and len(parts) == 4:
        if parts[1].isdigit():                       # host:port:user:pass
            auth, parts = f"{parts[2]}:{parts[3]}", parts[:2]
        elif parts[3].isdigit():                     # user:pass:host:port
            auth, parts = f"{parts[0]}:{parts[1]}", parts[2:]
    if scheme not in _SCHEMES or len(parts) != 2 or not _HOST_RE.fullmatch(parts[0]):
        return None
    if not parts[1].isdigit() or not 0 < int(parts[1]) < 65536:
        return None
    if auth:
        user, _, password = auth.partition(":")
        auth = f"{quote(unquote(user), safe='')}:{quote(unquote(password), safe='')}@"
    return f"{scheme}://{auth}{parts[0]}:{parts[1]}"


def parse_proxy_lines(text: str) -> tuple[list[str], list[str]]:
    """Понимает любые популярные форматы прокси. Возвращает (распознанные, ошибочные)."""
    ok, bad = [], []
    for line in re.split(r"[,;\s]+", text):
        if line:
            proxy = _proxy(line)
            if proxy:
                ok.append(proxy)
            else:
                bad.append(line)
    return ok, bad
