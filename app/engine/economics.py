"""Unit economics: profit, margin and the price needed for a target margin.

Single source of truth for the margin floor. The Google Sheet formulas mirror this file
(see sheets/template.py: MIN_PRICE_FORMULA) for display only; the engine never trusts the sheet value.

Model (per unit, price p) — follows the owner's unit-economics file (FromKorea, 2026-12-03):
    payout     = p * (1 - k - r - tr) - L          k: Ozon sales commission (per scheme)
                                                    r: other price-proportional costs = acquiring + packaging%
                                                       + losses % + advertising (DRR / buyout share)
                                                    tr: tax on revenue (УСН 6%, VAT part)
                                                    L: ₽ per unit = logistics + last mile [+ FBS processing]
                                                       + returns (% of logistics) + storage
    profit     = (1 - tp) * (payout - E)            E: own costs ₽ (cost + fixed packaging + inbound + other)
                                                    tp: tax on profit (УСН 15%); a loss is not taxed
    margin     = profit / p
Solving profit = m * p for p:
    p(m) = (1 - tp) * (L + E) / ((1 - tp) * (1 - k - a - tr) - m)
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum

D0, D1 = Decimal(0), Decimal(1)
IMPOSSIBLE = Decimal("999999999")


class TaxMode(StrEnum):
    USN6 = "УСН 6%"
    USN15 = "УСН 15%"
    USN15_VAT5 = "УСН 15% + НДС 5%"
    USN15_VAT7 = "УСН 15% + НДС 7%"
    OSNO_VAT22 = "ОСНО (НДС 22%)"


# (tax on revenue share, tax on profit share). VAT is inside the price: share = v / (1 + v).
TAX_PARAMS: dict[TaxMode, tuple[Decimal, Decimal]] = {
    TaxMode.USN6: (Decimal("0.06"), D0),
    TaxMode.USN15: (D0, Decimal("0.15")),
    TaxMode.USN15_VAT5: (Decimal(5) / Decimal(105), Decimal("0.15")),
    TaxMode.USN15_VAT7: (Decimal(7) / Decimal(107), Decimal("0.15")),
    TaxMode.OSNO_VAT22: (Decimal(22) / Decimal(122), Decimal("0.25")),
}


class Scheme(StrEnum):
    FBO = "FBO"
    FBS = "FBS"
    BOTH = "Обе"


@dataclass(frozen=True)
class OzonCosts:
    """Per-scheme Ozon costs taken from /v5/product/info/prices."""

    commission: Decimal  # fraction, e.g. 0.20
    logistics: Decimal  # ₽ per unit (worst case: max trunk + last mile [+ first mile for FBS])


@dataclass(frozen=True)
class UnitInputs:
    own_costs: Decimal  # cost + packaging + inbound delivery + other, ₽
    tax: TaxMode
    scheme: Scheme
    fbo: OzonCosts
    fbs: OzonCosts
    price_rate: Decimal  # r: acquiring + packaging% + losses% + ads, fraction of price


def _schemes(u: UnitInputs) -> list[OzonCosts]:
    return {Scheme.FBO: [u.fbo], Scheme.FBS: [u.fbs], Scheme.BOTH: [u.fbo, u.fbs]}[u.scheme]


def profit(price: Decimal, u: UnitInputs, costs: OzonCosts) -> Decimal:
    tr, tp = TAX_PARAMS[u.tax]
    payout = price * (D1 - costs.commission - u.price_rate - tr) - costs.logistics
    base = payout - u.own_costs
    # Loss is not taxed (УСН 15 minimum tax 1% is annual and ignored per unit).
    return base * (D1 - tp) if base > 0 else base


def margin(price: Decimal, u: UnitInputs) -> Decimal:
    """Worst margin across the product's schemes, as a fraction of price."""
    if price <= 0:
        return Decimal(-1)
    return min(profit(price, u, c) / price for c in _schemes(u))


def price_for_margin(m: Decimal, u: UnitInputs) -> Decimal:
    """Smallest whole-ruble price reaching margin m on every scheme. IMPOSSIBLE if unreachable."""
    tr, tp = TAX_PARAMS[u.tax]
    best = D0
    for c in _schemes(u):
        if m < 0:
            # Negative target: loss is untaxed, so solve without the profit tax.
            den = D1 - c.commission - u.price_rate - tr - m
            num = c.logistics + u.own_costs
        else:
            den = (D1 - tp) * (D1 - c.commission - u.price_rate - tr) - m
            num = (D1 - tp) * (c.logistics + u.own_costs)
        if den <= 0:
            return IMPOSSIBLE
        best = max(best, num / den)
    return best.quantize(D1, rounding=ROUND_CEILING)


def logistics_fbo(c) -> Decimal:
    """Ozon FBO ₽ per unit: max trunk logistics + last mile."""
    return c.fbo_direct_flow_trans_max_amount + c.fbo_deliv_to_customer_amount


def logistics_fbs(c) -> Decimal:
    """Ozon FBS ₽ per unit: max shipment processing + max trunk logistics + last mile."""
    return c.fbs_first_mile_max_amount + c.fbs_direct_flow_trans_max_amount + c.fbs_deliv_to_customer_amount
