"""Builds economics.UnitInputs for one product from the sheet row, Ozon tariffs and global settings.

Cost model follows the owner's unit-economics file:
  price-proportional: acquiring % + packaging % + losses % + advertising (DRR / buyout share)
  ₽ per unit:         Ozon logistics + last mile [+ FBS processing] + returns (% of trunk logistics) + storage
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.engine.economics import OzonCosts, UnitInputs, logistics_fbo, logistics_fbs
from app.ozon.models import PriceInfo
from app.sheets.reader import GlobalSettings, MarginRow

MIN_BUYOUT = Decimal("0.05")


def _pct(v: Decimal) -> Decimal:
    """Ozon returns commission as percent (20 = 20%)."""
    return v / 100 if v > 1 else v


@dataclass(frozen=True)
class BuiltInputs:
    unit: UnitInputs
    ad_rate: Decimal  # DRR / buyout
    buyout: Decimal
    buyout_source: str  # sheet | ozon | default


def build_unit(
    m: MarginRow, pi: PriceInfo, gs: GlobalSettings, buyout_auto: Decimal | None = None
) -> BuiltInputs | None:
    """None when the product cannot be evaluated (no cost price)."""
    own = m.own_costs
    if own is None:
        return None
    c = pi.commissions
    ret = gs.returns_pct
    l_fbo = logistics_fbo(c) + ret * c.fbo_direct_flow_trans_max_amount + m.storage
    l_fbs = logistics_fbs(c) + ret * c.fbs_direct_flow_trans_max_amount + m.storage

    if m.buyout:
        buyout, src = m.buyout, "sheet"
    elif buyout_auto:
        buyout, src = buyout_auto, "ozon"
    else:
        buyout, src = gs.default_buyout, "default"
    buyout = max(buyout, MIN_BUYOUT)
    drr = m.drr if m.drr is not None else gs.default_drr
    ad_rate = drr / buyout
    rate = gs.acquiring_pct + gs.packaging_pct + gs.losses_pct + ad_rate

    unit = UnitInputs(
        own_costs=own,
        tax=m.tax,
        scheme=m.scheme,
        fbo=OzonCosts(_pct(c.sales_percent_fbo), l_fbo),
        fbs=OzonCosts(_pct(c.sales_percent_fbs), l_fbs),
        price_rate=rate,
    )
    return BuiltInputs(unit, ad_rate, buyout, src)


def buyout_from_sales(ordered: Decimal, delivered: Decimal, returns: Decimal) -> Decimal | None:
    """Share of ordered units that stayed with the buyer. None if too little data (<10 orders)."""
    if ordered < 10:
        return None
    return max(Decimal(0), min(Decimal(1), (delivered - returns) / ordered))
