"""Persistent state. Source of truth for price history, rollback and the per-hour update counter."""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

Money = Numeric(12, 2)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class ChangeStatus(enum.StrEnum):
    APPLIED = "applied"
    DRY_RUN = "dry_run"
    BLOCKED = "blocked"  # stopped by a guard
    ERROR = "error"  # Ozon rejected / transport error
    PENDING = "pending"  # anomaly, waiting for Telegram approval
    REJECTED = "rejected"  # anomaly rejected by owner
    SKIPPED = "skipped"  # below min delta, nothing to send


class Product(Base):
    __tablename__ = "products"
    offer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    sku: Mapped[int | None] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(512), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Cycle(Base):
    __tablename__ = "cycles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mode: Mapped[str] = mapped_column(String(16))  # dry_run | live
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|failed|stopped
    n_products: Mapped[int] = mapped_column(Integer, default=0)
    n_changed: Mapped[int] = mapped_column(Integer, default=0)
    n_errors: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class PriceSnapshot(Base):
    """What Ozon reported at the start of a cycle (used for rollback and 'yesterday' anomaly checks)."""

    __tablename__ = "price_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cycle_id: Mapped[int | None] = mapped_column(ForeignKey("cycles.id", ondelete="SET NULL"))
    offer_id: Mapped[str] = mapped_column(String(64))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    price: Mapped[Decimal] = mapped_column(Money)
    old_price: Mapped[Decimal | None] = mapped_column(Money)
    min_price: Mapped[Decimal | None] = mapped_column(Money)
    marketing_seller_price: Mapped[Decimal | None] = mapped_column(Money)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)  # commissions, indexes, stocks, metrics

    __table_args__ = (Index("ix_snap_offer_ts", "offer_id", "ts"),)


class PriceChange(Base):
    __tablename__ = "price_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cycle_id: Mapped[int | None] = mapped_column(ForeignKey("cycles.id", ondelete="SET NULL"))
    offer_id: Mapped[str] = mapped_column(String(64))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    strategy: Mapped[str] = mapped_column(String(32))
    old_price: Mapped[Decimal] = mapped_column(Money)
    new_price: Mapped[Decimal] = mapped_column(Money)
    new_old_price: Mapped[Decimal | None] = mapped_column(Money)
    new_min_price: Mapped[Decimal | None] = mapped_column(Money)
    buyer_price: Mapped[Decimal | None] = mapped_column(Money)
    margin_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[ChangeStatus] = mapped_column(Enum(ChangeStatus, native_enum=False, length=16))
    error: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), default="engine")  # engine|rollback|approval|manual

    __table_args__ = (
        Index("ix_change_offer_ts", "offer_id", "ts"),
        Index("ix_change_status_ts", "status", "ts"),
    )


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(ForeignKey("price_changes.id", ondelete="CASCADE"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str | None] = mapped_column(String(16))  # approved|rejected|expired
    tg_message_id: Mapped[int | None] = mapped_column(Integer)


class AppState(Base):
    """Bot-side overrides (/stop, /dryrun) and misc key-value state shared by worker and bot."""

    __tablename__ = "app_state"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Notification(Base):
    """Dedup of unsolicited Telegram events (one message per event, no spam every cycle)."""

    __tablename__ = "notifications"
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
