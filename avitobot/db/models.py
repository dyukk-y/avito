from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Telegram ID
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    is_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    is_blocked_bot: Mapped[bool] = mapped_column(Boolean, default=False)  # пользователь заблокировал бота

    # Настройки
    quiet_from: Mapped[int | None] = mapped_column(Integer)   # час начала «тихих часов»
    quiet_to: Mapped[int | None] = mapped_column(Integer)
    signature: Mapped[str] = mapped_column(String(64), default="")
    msg_style: Mapped[str] = mapped_column(String(8), default="full")   # full | short
    show_photos: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_price_drop: Mapped[bool] = mapped_column(Boolean, default=True)
    # Отдельные настройки для Авито и Дрома (JSON, см. avitobot/prefs.py)
    site_prefs: Mapped[str] = mapped_column(Text, default="")

    # Ежедневная сводка: час (местное время) или NULL — выключена
    digest_hour: Mapped[int | None] = mapped_column(Integer)
    digest_last: Mapped[str] = mapped_column(String(10), default="")    # дата последней сводки, ГГГГ-ММ-ДД

    searches: Mapped[list["Search"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    # search — обычный поиск; links — служебный «поиск» для объявлений, присланных ссылкой
    kind: Mapped[str] = mapped_column(String(8), default="search")
    site: Mapped[str] = mapped_column(String(8), default="avito")       # avito | drom
    # Параметры мастера (JSON) — чтобы перестроить ссылку при изменении настроек; пусто — ссылка вставлена вручную
    spec: Mapped[str] = mapped_column(Text, default="")
    # Фильтры по автомобилю (JSON): год, пробег, коробка, топливо, привод, «без битых»
    car_filters: Mapped[str] = mapped_column(Text, default="")
    silent: Mapped[bool] = mapped_column(Boolean, default=False)       # уведомления без звука
    loud_good: Mapped[bool] = mapped_column(Boolean, default=False)    # …кроме выгодных: они со звуком
    # Свой набор правил фильтра шлака (JSON-список); пусто — как в профиле площадки
    junk: Mapped[str] = mapped_column(Text, default="")
    junk_total: Mapped[int] = mapped_column(Integer, default=0)        # сколько шлака отсеяно за всё время
    url: Mapped[str] = mapped_column(Text)
    interval: Mapped[int] = mapped_column(Integer, default=300)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    min_price: Mapped[int | None] = mapped_column(BigInteger)
    max_price: Mapped[int | None] = mapped_column(BigInteger)
    include_words: Mapped[str] = mapped_column(Text, default="")
    exclude_words: Mapped[str] = mapped_column(Text, default="")
    below_market: Mapped[int] = mapped_column(Integer, default=0)  # слать только если дешевле рынка на N%
    scope_at: Mapped[datetime | None] = mapped_column(DateTime)    # с какого момента действует нынешняя выдача (ссылку меняли)
    min_score: Mapped[int] = mapped_column(Integer, default=0)     # слать только с оценкой не ниже N (0 — все)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    next_check_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str] = mapped_column(Text, default="")
    error_streak: Mapped[int] = mapped_column(Integer, default=0)
    checks: Mapped[int] = mapped_column(Integer, default=0)
    found: Mapped[int] = mapped_column(Integer, default=0)
    last_count: Mapped[int] = mapped_column(Integer, default=0)
    advice: Mapped[str] = mapped_column(Text, default="")              # 💡 последний совет (JSON, см. advisor.py)

    user: Mapped[User] = relationship(back_populates="searches")


class Item(Base):
    """Объявление, увиденное в выдаче конкретного поиска."""
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("search_id", "item_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    price: Mapped[int | None] = mapped_column(BigInteger)
    first_price: Mapped[int | None] = mapped_column(BigInteger)
    description: Mapped[str] = mapped_column(Text, default="")
    address: Mapped[str] = mapped_column(String(255), default="")
    date_text: Mapped[str] = mapped_column(String(64), default="")
    image_url: Mapped[str | None] = mapped_column(Text)
    images: Mapped[str] = mapped_column(Text, default="")   # JSON: все фото со страницы объявления
    seller: Mapped[str] = mapped_column(String(128), default="")
    has_delivery: Mapped[bool] = mapped_column(Boolean, default=False)
    specs: Mapped[str] = mapped_column(String(300), default="")
    seller_type: Mapped[str] = mapped_column(String(40), default="")
    seller_rating: Mapped[str] = mapped_column(String(40), default="")
    extra: Mapped[str] = mapped_column(Text, default="")    # JSON: просмотры, давно ли продавец на сайте, как быстро отвечает
    params: Mapped[str] = mapped_column(Text, default="")   # JSON характеристик со страницы объявления
    is_full: Mapped[bool] = mapped_column(Boolean, default=False)
    full_at: Mapped[datetime | None] = mapped_column(DateTime)            # когда последний раз читали страницу объявления
    first_seen: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    notified: Mapped[bool] = mapped_column(Boolean, default=False)
    fp: Mapped[str] = mapped_column(String(250), default="", index=True)   # отпечаток для поиска перевыложенных
    skip_reason: Mapped[str] = mapped_column(String(80), default="")      # почему не прислано
    seller_id: Mapped[str] = mapped_column(String(80), default="")        # профиль продавца — для «не показывать продавца»
    # Цена, от которой считаем снижение: последняя, о которой знает пользователь
    base_price: Mapped[int | None] = mapped_column(BigInteger)


class Favorite(Base):
    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "item_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    price: Mapped[int | None] = mapped_column(BigInteger)
    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    first_price: Mapped[int | None] = mapped_column(BigInteger)            # цена, когда добавили
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)          # когда бот последний раз открывал объявление
    gone: Mapped[bool] = mapped_column(Boolean, default=False)             # снято с публикации
    reserved: Mapped[bool] = mapped_column(Boolean, default=False)         # забронировано
    # Ведение сделки: этап, заметка, желаемая цена, напоминание
    stage: Mapped[str] = mapped_column(String(8), default="watch")         # ключ из avitobot/deals.py
    note: Mapped[str] = mapped_column(Text, default="")
    target_price: Mapped[int | None] = mapped_column(BigInteger)
    remind_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    looked: Mapped[str] = mapped_column(Text, default="")                  # что уже проверили на встрече: ключи шагов через запятую
    image_url: Mapped[str | None] = mapped_column(Text)


class PricePoint(Base):
    """Изменение цены объявления. Первая цена и дата — в самом объявлении, здесь только перемены."""
    __tablename__ = "price_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[str] = mapped_column(String(20), index=True)
    price: Mapped[int] = mapped_column(BigInteger)
    at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MarketDay(Base):
    """Цены выдачи за день — для графика «куда идёт рынок»."""
    __tablename__ = "market_days"

    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)          # ГГГГ-ММ-ДД, местная дата
    median: Mapped[int] = mapped_column(BigInteger)
    low: Mapped[int] = mapped_column(BigInteger)
    high: Mapped[int] = mapped_column(BigInteger)
    count: Mapped[int] = mapped_column(Integer)


class BlockedSeller(Base):
    """Продавцы, чьи объявления пользователь больше не хочет видеть."""
    __tablename__ = "blocked_sellers"
    __table_args__ = (UniqueConstraint("user_id", "seller_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    seller_id: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(128), default="")


class Hidden(Base):
    __tablename__ = "hidden"
    __table_args__ = (UniqueConstraint("user_id", "item_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(String(20))


class Template(Base):
    """Свои заготовленные вопросы пользователя."""
    __tablename__ = "templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(String(250))


class Pending(Base):
    """Уведомления, отложенные на «тихие часы»."""
    __tablename__ = "pending"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_pk: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16), default="new")  # new | price | free
    old_price: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class KV(Base):
    """Настройки бота, которые меняются прямо в Telegram (владелец, доступ, прокси, лимиты)."""
    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
