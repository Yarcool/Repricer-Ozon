"""«Конкуренты» (simple version): reacts to the minimal analogue price from Ozon price_indexes.

Per-SKU competitor prices are postponed by the owner (2026-12-03); sources plug in via competitors/sources.py.
No data → no change and an alert.
"""

from __future__ import annotations

from decimal import Decimal

from app.sheets.schema import CompetitorMode, StepUnit
from app.strategies.base import ProductContext, Proposal, shift_for_buyer_price


class CompetitorsStrategy:
    name = "Конкуренты"

    def propose(self, ctx: ProductContext) -> Proposal:
        row = ctx.competitor
        if row is None or not row.active:
            return Proposal(
                None, "нет активной строки в «Конкуренты»", alert="конкуренты: строка не настроена"
            )
        idx = getattr(ctx.price.price_indexes, ctx.settings.competitor_index, None)
        ref = idx.min_price_in_seller if idx else None
        if not ref:
            return Proposal(
                None, "цена конкурентов не получена", alert="конкуренты: нет данных price_indexes"
            )
        step = row.step if row.unit == StepUnit.RUB else ref * row.step / 100
        target = {
            CompetitorMode.BELOW: ref - step,
            CompetitorMode.EQUAL: ref,
            CompetitorMode.ABOVE: ref + step,
        }[row.mode]
        if abs(ctx.buyer_price - target) < Decimal(1):
            return Proposal(None, f"уже на уровне конкурентов ({target})")
        return Proposal(
            shift_for_buyer_price(ctx, target), f"мин. цена конкурентов {ref}: {row.mode.value} {row.step}"
        )
