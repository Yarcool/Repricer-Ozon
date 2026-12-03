"""«Маржинальность»: keep the price above the profitability floor; optionally pull it to the target margin.

The floor itself is applied by the calculator for every strategy. This strategy only adds the target.
"""

from __future__ import annotations

from app.engine.economics import IMPOSSIBLE, price_for_margin
from app.strategies.base import ProductContext, Proposal


class MarginStrategy:
    name = "Маржинальность"

    def propose(self, ctx: ProductContext) -> Proposal:
        target = None
        if ctx.margin_row and ctx.margin_row.target_margin is not None:
            target = ctx.margin_row.target_margin
        elif ctx.settings.default_target_margin is not None:
            target = ctx.settings.default_target_margin
        if target is None or ctx.unit is None:
            return Proposal(None, "держим текущую цену, контроль пола маржи")
        p = price_for_margin(target, ctx.unit.unit)
        if p == IMPOSSIBLE:
            return Proposal(
                None, f"целевая маржа {target:.0%} недостижима", alert="целевая маржа недостижима"
            )
        return Proposal(p, f"цена для целевой маржи {target:.0%}")
