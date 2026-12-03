"""«МРЦ»: buyer price must not be below the supplier's MRC.

Owner's decision (2026-12-03): MRC is a lower bound on the site price, not a target. The calculator applies
MRC as a hard floor for every product that has it; this strategy additionally raises the price when the
seller's own promotions pushed the buyer price below MRC.
"""

from __future__ import annotations

from app.strategies.base import ProductContext, Proposal, shift_for_buyer_price


class MrcStrategy:
    name = "МРЦ"

    def propose(self, ctx: ProductContext) -> Proposal:
        mrc = ctx.strategy.mrc
        if not mrc:
            return Proposal(None, "МРЦ не задана", alert="стратегия МРЦ без значения МРЦ")
        if ctx.buyer_price >= mrc:
            return Proposal(None, f"цена покупателя {ctx.buyer_price} ≥ МРЦ {mrc}")
        p = shift_for_buyer_price(ctx, mrc)
        return Proposal(p, f"цена покупателя {ctx.buyer_price} < МРЦ {mrc}: поднимаем")
