"""«Кросс-цена»: buyer price on Ozon = group's reference price ± tolerance.

Reference sources (extensible): manual value in «Кросс-цены», or price_indexes.self_marketplaces_index_data
(your own minimal price on other marketplaces, reported by Ozon). WB/ЯМ/Авито sources plug in via
`crossmarket/sources.py` later.
"""

from __future__ import annotations

from decimal import Decimal

from app.sheets.schema import CrossSource
from app.strategies.base import ProductContext, Proposal, shift_for_buyer_price


def reference_price(ctx: ProductContext) -> tuple[Decimal | None, Decimal, str]:
    """(reference, tolerance, source label). Own row wins over group rows."""
    rows = [r for r in ctx.cross if r.active]
    own = [r for r in rows if r.offer_id == ctx.offer_id]
    for r in own + [r for r in rows if r not in own]:
        if r.source == CrossSource.PRICE_INDEX:
            v = ctx.price.price_indexes.self_marketplaces_index_data.min_price_in_seller
            if v:
                return v, r.tolerance, "ваша мин. цена на других площадках (Ozon price_indexes)"
        elif r.source == CrossSource.MANUAL and r.reference:
            return r.reference, r.tolerance, f"эталон группы {r.group or ctx.offer_id}"
    return None, Decimal(0), ""


class CrossStrategy:
    name = "Кросс-цена"

    def propose(self, ctx: ProductContext) -> Proposal:
        ref, tol, src = reference_price(ctx)
        if ref is None:
            return Proposal(None, "нет эталонной цены", alert="кросс-цена: эталон не найден")
        lo, hi = ref * (1 - tol), ref * (1 + tol)
        bp = ctx.buyer_price
        if lo <= bp <= hi:
            return Proposal(None, f"цена покупателя {bp} в допуске от {src} {ref}")
        return Proposal(shift_for_buyer_price(ctx, ref), f"выравниваем к {src}: {ref}")
