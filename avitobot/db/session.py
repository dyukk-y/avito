from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from .models import Base

engine: AsyncEngine | None = None
SessionFactory: async_sessionmaker | None = None


def _sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


async def init_db(url: str) -> async_sessionmaker:
    global engine, SessionFactory
    engine = create_async_engine(url, echo=False)
    if url.startswith("sqlite"):
        event.listen(engine.sync_engine, "connect", _sqlite_pragmas)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)
        await conn.run_sync(_add_missing_indexes)
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    return SessionFactory


def _add_missing_columns(conn) -> None:
    """Простая авто-миграция: новые колонки добавляются в существующую базу при обновлении бота."""
    insp = inspect(conn)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            col_type = col.type.compile(dialect=conn.dialect)
            default = ""
            if col.default is not None and getattr(col.default, "is_scalar", False):
                val = col.default.arg
                if isinstance(val, bool):
                    val = int(val)
                default = f" DEFAULT {val!r}" if isinstance(val, str) else f" DEFAULT {val}"
            conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col_type}{default}'))


def _add_missing_indexes(conn) -> None:
    """Индексы для колонок, добавленных авто-миграцией (create_all не трогает уже существующие таблицы)."""
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            index.create(conn, checkfirst=True)


def session():
    if SessionFactory is None:
        raise RuntimeError("База не инициализирована: вызовите init_db()")
    return SessionFactory()


async def backup(path: Path) -> None:
    """Целостная копия базы на ходу (VACUUM INTO) — бот при этом продолжает работать."""
    if engine is None or engine.dialect.name != "sqlite":
        raise RuntimeError("резервная копия поддерживается только для SQLite")
    async with engine.connect() as conn:
        await (await conn.execution_options(isolation_level="AUTOCOMMIT")).execute(
            text("VACUUM INTO :path"), {"path": str(path)})


def db_file() -> Path | None:
    """Файл базы; None — база не SQLite или живёт только в памяти."""
    if engine is None or engine.dialect.name != "sqlite" or engine.url.database in (None, "", ":memory:"):
        return None
    return Path(engine.url.database)


async def swap(new: Path) -> None:
    """Подменяет базу другим файлом на ходу. Не открылся — возвращаем прежний."""
    path = db_file()
    if engine is None or path is None:
        raise RuntimeError("восстановление поддерживается только для SQLite")
    url = engine.url.render_as_string(hide_password=False)
    async with engine.connect() as conn:                     # всё из журнала — в сам файл, иначе прежняя копия будет неполной
        await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    await close_db()
    before = path.with_name(path.name + ".before")

    def put(src: Path) -> None:
        for tail in ("-wal", "-shm"):
            Path(f"{path}{tail}").unlink(missing_ok=True)
        os.replace(src, path)

    os.replace(path, before)
    try:
        put(new)
        await init_db(url)
    except BaseException:
        await close_db()
        put(before)
        await init_db(url)
        raise


async def close_db() -> None:
    if engine is not None:
        await engine.dispose()
