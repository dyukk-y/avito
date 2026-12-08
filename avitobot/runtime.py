"""Настройки, которые меняются прямо в боте (хранятся в базе, переменные окружения — только значения по умолчанию).

Владелец: первый, кто написал боту /start (если ADMIN_IDS не задан). Он настраивает всё остальное кнопками.
"""
from __future__ import annotations

import json
import secrets

from .config import Settings
from .db import repo


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.owner_id: int | None = None
        self.admins: set[int] = set(settings.admin_ids)
        self.is_private: bool = settings.is_private if settings.ACCESS_MODE or settings.admin_ids else True
        self.proxies: list[str] = list(settings.proxies)
        self.fetch_mode: str = settings.FETCH_MODE
        self.min_interval: int = settings.MIN_INTERVAL
        self.max_searches: int = settings.MAX_SEARCHES_PER_USER
        self.invite_code: str = ""
        self.on_proxies_changed = None   # колбэк: обновить пул прокси в загрузчике
        self.on_mode_changed = None

    async def load(self) -> None:
        kv = await repo.kv_all()
        if kv.get("owner_id", "").isdigit():
            self.owner_id = int(kv["owner_id"])
            self.admins.add(self.owner_id)
        if "admins" in kv:
            self.admins |= {int(x) for x in json.loads(kv["admins"])}
        if "private" in kv:
            self.is_private = kv["private"] == "1"
        if "proxies" in kv:
            self.proxies = json.loads(kv["proxies"])
        if kv.get("fetch_mode") in {"auto", "http", "browser"}:
            self.fetch_mode = kv["fetch_mode"]
        if kv.get("min_interval", "").isdigit():
            self.min_interval = int(kv["min_interval"])
        if kv.get("max_searches", "").isdigit():
            self.max_searches = int(kv["max_searches"])
        self.invite_code = kv.get("invite_code", "")

    # ------------------------------------------------------------ владелец и доступ

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admins

    @property
    def has_owner(self) -> bool:
        return self.owner_id is not None or bool(self.settings.admin_ids)

    async def claim_owner(self, user_id: int) -> None:
        self.owner_id = user_id
        self.admins.add(user_id)
        await repo.kv_set("owner_id", str(user_id))

    async def set_admin(self, user_id: int, value: bool) -> None:
        if value:
            self.admins.add(user_id)
        elif user_id != self.owner_id and user_id not in self.settings.admin_ids:
            self.admins.discard(user_id)
        await repo.kv_set("admins", json.dumps(sorted(self.admins - set(self.settings.admin_ids))))

    async def set_private(self, value: bool) -> None:
        self.is_private = value
        await repo.kv_set("private", "1" if value else "0")

    async def new_invite(self) -> str:
        self.invite_code = secrets.token_urlsafe(9)
        await repo.kv_set("invite_code", self.invite_code)
        return self.invite_code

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


def parse_proxy_lines(text: str) -> tuple[list[str], list[str]]:
    """Понимает любые популярные форматы прокси. Возвращает (распознанные, ошибочные)."""
    ok, bad = [], []
    for raw in text.replace(",", "\n").replace(";", "\n").splitlines():
        line = raw.strip()
        if not line:
            continue
        if "://" in line:
            scheme, rest = line.split("://", 1)
            if scheme.lower() not in {"http", "https", "socks5", "socks5h", "socks4"}:
                bad.append(line)
                continue
            ok.append(f"{scheme.lower()}://{rest}")
            continue
        if "@" in line:  # user:pass@host:port
            ok.append(f"http://{line}")
            continue
        parts = line.split(":")
        if len(parts) == 2 and parts[1].isdigit():  # host:port
            ok.append(f"http://{line}")
        elif len(parts) == 4 and parts[1].isdigit():  # host:port:user:pass
            ok.append(f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}")
        elif len(parts) == 4 and parts[3].isdigit():  # user:pass:host:port
            ok.append(f"http://{parts[0]}:{parts[1]}@{parts[2]}:{parts[3]}")
        else:
            bad.append(line)
    return ok, bad
