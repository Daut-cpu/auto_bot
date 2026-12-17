"""Схема БД (раздел 14). Персональные данные пользователей — только Telegram ID."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# ---- строковые «перечисления» (хранятся как VARCHAR, расширяются без миграций enum) ----
class Role:
    FREE = "FREE"
    PREMIUM = "PREMIUM"


class UserStatus:
    ACTIVE = "active"
    BLOCKED_BY_ADMIN = "blocked_by_admin"
    BOT_BLOCKED_BY_USER = "bot_blocked_by_user"


class Category:
    AUTO = "auto"
    PROPERTY_SALE = "property_sale"
    PROPERTY_RENT = "property_rent"
    ALL = (AUTO, PROPERTY_SALE, PROPERTY_RENT)


class ListingStatus:
    ACTIVE = "active"
    REMOVED = "removed"


class NotifyState:
    PENDING = "pending"  # нужно сопоставить с фильтрами
    DONE = "done"  # сопоставлено
    SKIP = "skip"  # прогрев / повторное обнаружение — не рассылать


class NotificationStatus:
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


def _now_default():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    role: Mapped[str] = mapped_column(String(16), default=Role.FREE, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=UserStatus.ACTIVE, nullable=False)
    bot_blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = _now_default()

    filters: Mapped[list["Filter"]] = relationship(back_populates="user", cascade="all, delete-orphan", passive_deletes=True)


class Subscription(Base):
    """Архитектура будущих подписок (1/3/6/12 мес.). Платежи в MVP не подключены."""

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    plan_months: Mapped[int | None] = mapped_column(Integer)  # 1, 3, 6, 12; None — бессрочно (вручную)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active / expired / cancelled
    starts_at: Mapped[datetime] = _now_default()
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    granted_manually: Mapped[bool] = mapped_column(Boolean, default=True)


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    warmup_mode: Mapped[bool] = mapped_column(Boolean, default=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=10)
    # Домен источника и разрешённые домены CDN для фото (раздел 15.3)
    domains: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    photo_domains: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_found: Mapped[int] = mapped_column(Integer, default=0)
    run_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    running_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Location(Base):
    __tablename__ = "locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))  # city / district / village
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    synonyms: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class VehicleCatalog(Base):
    """Справочник марок/моделей; пополняется из данных источников."""

    __tablename__ = "vehicle_catalog"
    __table_args__ = (UniqueConstraint("make", "model", name="uq_vehicle_make_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    make: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(64), default="")  # "" — запись марки


class Listing(Base):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_listing_source_ext"),
        Index("ix_listing_source_urlhash", "source_id", "url_hash"),
        Index("ix_listing_cat_status", "category", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    external_id: Mapped[str | None] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    category: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")  # уже с маскированием контактов

    price_original: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    price_rub: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    rate_used: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))
    rate_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_period: Mapped[str | None] = mapped_column(String(16))  # day / month / season

    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    location_raw: Mapped[str | None] = mapped_column(Text)
    address: Mapped[str | None] = mapped_column(Text)

    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = _now_default()
    last_seen_at: Mapped[datetime] = _now_default()
    updated_at: Mapped[datetime] = _now_default()
    details_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[str] = mapped_column(String(16), default=ListingStatus.ACTIVE)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_passes: Mapped[int] = mapped_column(Integer, default=0)
    notify_state: Mapped[str] = mapped_column(String(16), default=NotifyState.PENDING, index=True)

    photo_urls: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    photo_file_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    list_signature: Mapped[str | None] = mapped_column(String(64))

    auto: Mapped["AutoDetails | None"] = relationship(cascade="all, delete-orphan", passive_deletes=True, lazy="selectin")
    prop: Mapped["PropertyDetails | None"] = relationship(cascade="all, delete-orphan", passive_deletes=True, lazy="selectin")
    source: Mapped[Source] = relationship(lazy="joined", innerjoin=True)

    @property
    def effective_date(self) -> datetime:
        return self.published_at or self.first_seen_at


class AutoDetails(Base):
    __tablename__ = "auto_details"

    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"), primary_key=True)
    make: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(64))
    year: Mapped[int | None] = mapped_column(Integer)
    mileage: Mapped[int | None] = mapped_column(Integer)
    vehicle_type: Mapped[str | None] = mapped_column(String(32))
    body: Mapped[str | None] = mapped_column(String(32))
    engine: Mapped[str | None] = mapped_column(String(32))
    transmission: Mapped[str | None] = mapped_column(String(32))
    drive: Mapped[str | None] = mapped_column(String(32))
    engine_volume: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))


class PropertyDetails(Base):
    __tablename__ = "property_details"

    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"), primary_key=True)
    property_type: Mapped[str | None] = mapped_column(String(16))  # apartment / house / land
    deal_type: Mapped[str | None] = mapped_column(String(16))  # sale / rent
    rent_type: Mapped[str | None] = mapped_column(String(16))  # daily / long / winter
    rooms: Mapped[int | None] = mapped_column(Integer)
    area: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    floor: Mapped[int | None] = mapped_column(Integer)
    floors_total: Mapped[int | None] = mapped_column(Integer)
    condition: Mapped[str | None] = mapped_column(String(64))
    building_type: Mapped[str | None] = mapped_column(String(64))


class ListingRegistry(Base):
    """Реестр идентификаторов без ПД и контента (раздел 11.1)."""

    __tablename__ = "listing_registry"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_registry_source_ext"),
        Index("ix_registry_source_urlhash", "source_id", "url_hash"),
        Index("ix_registry_source_fp", "source_id", "fingerprint"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    external_id: Mapped[str | None] = mapped_column(String(128))
    url_hash: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    first_seen_at: Mapped[datetime] = _now_default()
    last_seen_at: Mapped[datetime] = _now_default()
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Filter(Base):
    __tablename__ = "filters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now_default()
    updated_at: Mapped[datetime] = _now_default()
    last_initial_search_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="filters")


class Notification(Base):
    """Факт отправки: уникальный ключ «пользователь + объявление» (раздел 11)."""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "listing_id", name="uq_notification_user_listing"),
        Index("ix_notification_status", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"), index=True)
    filter_id: Mapped[int | None] = mapped_column(ForeignKey("filters.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default=NotificationStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    without_photo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _now_default()
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExchangeRate(Base):
    __tablename__ = "exchange_rates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    currency: Mapped[str] = mapped_column(String(3), index=True)
    rate_to_rub: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    fetched_at: Mapped[datetime] = _now_default()
    source: Mapped[str] = mapped_column(String(256))


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = _now_default()
    action: Mapped[str] = mapped_column(String(64))
    target_user_hash: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(32), default="ok")
    details: Mapped[str | None] = mapped_column(Text)  # без ПД и секретов


class DeletionJournal(Base):
    """Журнал удалений аккаунтов (хэш ID) — для повторного применения после восстановления."""

    __tablename__ = "deletion_journal"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id_hash: Mapped[str] = mapped_column(String(64))
    deleted_at: Mapped[datetime] = _now_default()


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB)


class ParserRun(Base):
    """Технический журнал проходов парсеров (без ПД), хранится 14 дней."""

    __tablename__ = "parser_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = _now_default()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    found: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    unrecognized_locations: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class UnrecognizedLocation(Base):
    """Отчёт по нераспознанным локациям для пополнения справочника."""

    __tablename__ = "unrecognized_locations"

    raw: Mapped[str] = mapped_column(String(256), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen_at: Mapped[datetime] = _now_default()
