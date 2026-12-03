"""Strategy contract. A strategy only *proposes* a price; guards and floors are applied by the calculator."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.engine.unit_inputs import BuiltInputs
from app.ozon.analytics import SalesMetrics
from app.ozon.models import PriceInfo, StockInfo
from app.sheets.reader import (
    CompetitorRow,
    CrossRow,
    GlobalSettings,
    MarginRow,
    RuleRow,
    ScheduleRow,
    StrategyRow,
)


@dataclass
class ProductContext:
    offer_id: str
    now: datetime  # timezone-aware, Europe/Moscow
    price: PriceInfo
    strategy: StrategyRow
    settings: GlobalSettings
    margin_row: MarginRow | None = None
    unit: BuiltInputs | None = None
    stock: StockInfo | None = None
    sales: SalesMetrics | None = None
    rules: list[RuleRow] = field(default_factory=list)  # already filtered for this product, by priority
    schedule: list[ScheduleRow] = field(default_factory=list)  # for this product
    competitor: CompetitorRow | None = None
    cross: list[CrossRow] = field(default_factory=list)  # rows of this product's group
    state: dict[str, str] = field(default_factory=dict)  # persisted per-product state (engine-owned)

    @property
    def current(self) -> Decimal:
        return self.price.price.price

    @property
    def buyer_price(self) -> Decimal:
        """Price with the seller's own promotions (Ozon's extra discount is not visible on Premium Plus)."""
        return self.price.price.marketing_seller_price or self.current


@dataclass
class Proposal:
    price: Decimal | None  # None = no opinion, keep current
    reason: str
    alert: str | None = None  # something the owner must know (sent once to Telegram)


class Strategy(Protocol):
    name: str

    def propose(self, ctx: ProductContext) -> Proposal: ...


def shift_for_buyer_price(ctx: ProductContext, wanted_buyer: Decimal) -> Decimal:
    """Price that moves the buyer price to `wanted_buyer`, keeping the seller's own discount in rubles."""
    return ctx.current + (wanted_buyer - ctx.buyer_price)
