"""Typed views of Ozon responses (only the fields the repricer needs)."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, dict):  # money object {"amount": "...", "currency": "RUB"}
        v = v.get("amount")
        if v in (None, ""):
            return None
    return Decimal(str(v))


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ProductRef(_M):
    offer_id: str
    product_id: int
    sku: int | None = None
    archived: bool = False
    has_fbo_stocks: bool = False
    has_fbs_stocks: bool = False


class IndexData(_M):
    min_price: Decimal | None = None
    min_price_in_seller: Decimal | None = None
    price_index_value: Decimal | None = None

    @field_validator("min_price", "min_price_in_seller", "price_index_value", mode="before")
    @classmethod
    def _d(cls, v):
        v = _dec(v)
        return None if v == 0 else v  # Ozon returns 0 when no data


class PriceIndexes(_M):
    color_index: str = "WITHOUT_INDEX"
    competitor_index_data: IndexData = Field(default_factory=IndexData)
    ozon_index_data: IndexData = Field(default_factory=IndexData)
    external_index_data: IndexData = Field(default_factory=IndexData)
    self_marketplaces_index_data: IndexData = Field(default_factory=IndexData)


class Commissions(_M):
    sales_percent_fbo: Decimal = Decimal(0)
    sales_percent_fbs: Decimal = Decimal(0)
    fbo_deliv_to_customer_amount: Decimal = Decimal(0)
    fbo_direct_flow_trans_min_amount: Decimal = Decimal(0)
    fbo_direct_flow_trans_max_amount: Decimal = Decimal(0)
    fbo_return_flow_amount: Decimal = Decimal(0)
    fbs_deliv_to_customer_amount: Decimal = Decimal(0)
    fbs_direct_flow_trans_min_amount: Decimal = Decimal(0)
    fbs_direct_flow_trans_max_amount: Decimal = Decimal(0)
    fbs_first_mile_min_amount: Decimal = Decimal(0)
    fbs_first_mile_max_amount: Decimal = Decimal(0)
    fbs_return_flow_amount: Decimal = Decimal(0)

    @field_validator("*", mode="before")
    @classmethod
    def _d(cls, v):
        return _dec(v) or Decimal(0)


class PriceBlock(_M):
    price: Decimal
    old_price: Decimal | None = None
    min_price: Decimal | None = None
    marketing_seller_price: Decimal | None = None
    net_price: Decimal | None = None
    auto_action_enabled: bool = False
    auto_add_to_ozon_actions_list_enabled: bool = False
    currency_code: str = "RUB"
    vat: Decimal | None = None

    @field_validator(
        "price", "old_price", "min_price", "marketing_seller_price", "net_price", "vat", mode="before"
    )
    @classmethod
    def _d(cls, v):
        return _dec(v)


class MarketingAction(_M):
    title: str = ""
    date_from: str | None = None
    date_to: str | None = None
    value: Decimal | None = None


class MarketingActions(_M):
    actions: list[MarketingAction] = Field(default_factory=list)
    ozon_actions_exist: bool = False


class PriceInfo(_M):
    offer_id: str
    product_id: int
    price: PriceBlock
    commissions: Commissions = Field(default_factory=Commissions)
    acquiring: Decimal = Decimal(0)
    price_indexes: PriceIndexes = Field(default_factory=PriceIndexes)
    marketing_actions: MarketingActions = Field(default_factory=MarketingActions)
    volume_weight: Decimal | None = None

    @field_validator("acquiring", mode="before")
    @classmethod
    def _d(cls, v):
        return _dec(v) or Decimal(0)


class StockInfo(_M):
    offer_id: str
    product_id: int
    fbo_present: int = 0
    fbo_reserved: int = 0
    fbs_present: int = 0
    fbs_reserved: int = 0

    @property
    def available(self) -> int:
        return max(0, self.fbo_present - self.fbo_reserved) + max(0, self.fbs_present - self.fbs_reserved)


Toggle = Literal["UNKNOWN", "ENABLED", "DISABLED"]


class PriceUpdate(_M):
    offer_id: str
    price: Decimal
    old_price: Decimal | None = None  # None = don't send; 0 = reset
    min_price: Decimal | None = None
    auto_action_enabled: Toggle = "UNKNOWN"
    auto_add_to_ozon_actions_list_enabled: Toggle = "UNKNOWN"
    price_strategy_enabled: Toggle = "UNKNOWN"
    min_price_for_auto_actions_enabled: bool | None = None
    currency_code: str = "RUB"

    def to_api(self) -> dict:
        d: dict = {
            "offer_id": self.offer_id,
            "price": _fmt(self.price),
            "currency_code": self.currency_code,
            "auto_action_enabled": self.auto_action_enabled,
            "auto_add_to_ozon_actions_list_enabled": self.auto_add_to_ozon_actions_list_enabled,
            "price_strategy_enabled": self.price_strategy_enabled,
        }
        if self.old_price is not None:
            d["old_price"] = _fmt(self.old_price)
        if self.min_price is not None:
            d["min_price"] = _fmt(self.min_price)
        if self.min_price_for_auto_actions_enabled is not None:
            d["min_price_for_auto_actions_enabled"] = self.min_price_for_auto_actions_enabled
        return d


class ImportResult(_M):
    offer_id: str
    updated: bool
    errors: list[dict] = Field(default_factory=list)


class Action(_M):
    id: int
    title: str = ""
    action_type: str = ""
    date_start: str | None = None
    date_end: str | None = None
    is_participating: bool = False
    is_voucher_action: bool = False
    freeze_date: str | None = None
    discount_type: str | None = None
    discount_value: Decimal | None = None


class ActionProduct(_M):
    id: int  # product_id
    price: Decimal | None = None
    action_price: Decimal | None = None
    max_action_price: Decimal | None = None
    min_seller_price: Decimal | None = None
    website_price: Decimal | None = None
    add_mode: str | None = None

    @field_validator("price", "action_price", "max_action_price", "min_seller_price", mode="before")
    @classmethod
    def _d(cls, v):
        return _dec(v)


class SalesRow(_M):
    sku: int
    day: str
    ordered_units: Decimal = Decimal(0)
    revenue: Decimal = Decimal(0)
    delivered_units: Decimal = Decimal(0)
    returns: Decimal = Decimal(0)


def _fmt(d: Decimal) -> str:
    return f"{d.quantize(Decimal('0.01'))}"
