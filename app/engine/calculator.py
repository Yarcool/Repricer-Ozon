"""Deterministic price decision for one product. No I/O.

Order (ТЗ + owner decisions):
  strategy → schedule on top → rules on top → max step per cycle → daily limit
  → manual floor → ceiling → hard floors (margin floor, MRC) → rounding → min delta
  → hourly Ozon limit → anomaly (needs approval).
The margin floor always wins. Prices change only here, never by the AI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from app.engine import guards
from app.engine.economics import IMPOSSIBLE, margin, price_for_margin
from app.sheets.schema import StrategyName
from app.strategies.base import ProductContext, Strategy
from app.strategies.competitors import CompetitorsStrategy
from app.strategies.cross import CrossStrategy
from app.strategies.margin import MarginStrategy
from app.strategies.mrc import MrcStrategy
from app.strategies.rules import RulesStrategy, apply_rules
from app.strategies.schedule import ScheduleStrategy, apply_schedule

STRATEGIES: dict[StrategyName, Strategy] = {
    StrategyName.MRC: MrcStrategy(),
    StrategyName.MARGIN: MarginStrategy(),
    StrategyName.CROSS: CrossStrategy(),
    StrategyName.RULES: RulesStrategy(),
    StrategyName.SCHEDULE: ScheduleStrategy(),
    StrategyName.COMPETITORS: CompetitorsStrategy(),
}


class Status(StrEnum):
    CHANGE = "change"  # send to Ozon (or log as dry-run)
    SKIP = "skip"  # nothing to do
    PENDING = "pending"  # anomaly, owner must approve
    BLOCKED = "blocked"  # a guard stopped it


@dataclass
class History:
    price_24h_ago: Decimal | None = None
    yesterday_price: Decimal | None = None
    changes_last_hour: int = 0


@dataclass
class Decision:
    offer_id: str
    strategy: str
    current: Decimal
    status: Status
    new_price: Decimal | None = None
    old_price: Decimal | None = None  # to send; None = don't touch, 0 = reset
    min_price: Decimal | None = None  # to send to Ozon min_price
    auto_action: str = "UNKNOWN"  # ENABLED/DISABLED/UNKNOWN
    margin_floor: Decimal | None = None
    margin_after: Decimal | None = None
    margin_now: Decimal | None = None
    floor_hit: bool = False
    reasons: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str:
        return "; ".join(self.reasons)


STATE_FLOOR_RAISE = "floor_raise_at"


def _effective_floor(ctx: ProductContext, d: Decision, floor: Decimal) -> Decimal:
    """Owner's rule (2026-12-03) for products already below the margin floor:
    raise gradually (≤1%/day), and never raise products without ads (DRR empty or < 5%).
    The price is never lowered further in any case."""
    s, cur = ctx.settings, ctx.current
    if cur >= floor or s.floor_raise_mode == "сразу":
        return floor
    drr = ctx.margin_row.drr if ctx.margin_row else None
    if drr is None or drr < s.no_raise_drr_below:
        d.reasons.append(f"ниже пола маржи {floor}, но ДРР < {s.no_raise_drr_below:.0%} — не поднимаем")
        d.alerts.append(f"ниже пола маржи ({floor}), без рекламы — цену не поднимаем")
        return cur
    last = ctx.state.get(STATE_FLOOR_RAISE)
    if last and ctx.now - datetime.fromisoformat(last) < timedelta(hours=24):
        d.reasons.append(f"ниже пола маржи {floor}: следующий подъём не раньше чем через сутки")
        return cur
    target = min(floor, guards.round_rub(cur * (1 + s.floor_raise_daily_pct)))
    if target > cur:
        ctx.state[STATE_FLOOR_RAISE] = ctx.now.isoformat()
        d.reasons.append(f"ниже пола маржи {floor}: поднимаем на {s.floor_raise_daily_pct:.0%} в сутки")
    return target


def decide(ctx: ProductContext, hist: History, hourly_limit: int = 10) -> Decision:
    s, row = ctx.settings, ctx.strategy
    cur = ctx.current
    d = Decision(ctx.offer_id, row.strategy.value, cur, Status.SKIP)

    # --- economics: no cost price → never touch the price -----------------------------------
    if ctx.unit is None:
        d.status = Status.BLOCKED
        d.reasons.append("нет себестоимости в «Маржа» — цену не трогаем")
        d.alerts.append("нет себестоимости")
        return d
    unit = ctx.unit.unit
    min_m = ctx.margin_row.min_margin if ctx.margin_row else None
    min_m = s.default_min_margin if min_m is None else min_m
    floor = price_for_margin(min_m, unit)
    d.margin_now = margin(cur, unit)
    if floor == IMPOSSIBLE:
        d.status = Status.BLOCKED
        d.reasons.append(f"мин. маржа {min_m:.0%} недостижима при текущих тарифах")
        d.alerts.append("мин. маржа недостижима")
        return d
    d.margin_floor = floor
    if s.set_min_price:
        d.min_price = floor
    mrc_floor = guards.mrc_price_floor(row.mrc, cur, ctx.buyer_price)
    if row.mrc and mrc_floor and d.min_price is not None:
        d.min_price = max(d.min_price, mrc_floor)
    if row.mrc and s.mrc_disable_auto_actions and ctx.price.price.auto_action_enabled:
        d.auto_action = "DISABLED"
        d.reasons.append("товар с МРЦ: выключаем автоприменение акций")

    # --- strategy → schedule → rules ---------------------------------------------------------
    prop = STRATEGIES[row.strategy].propose(ctx)
    if prop.alert:
        d.alerts.append(prop.alert)
    price = prop.price if prop.price is not None else cur
    d.reasons.append(prop.reason)
    scheduled = row.strategy == StrategyName.SCHEDULE and prop.price is not None
    if row.schedule_on_top and row.strategy != StrategyName.SCHEDULE:
        price, why = apply_schedule(price, ctx)
        if why:
            d.reasons.append(why)
            scheduled = True
    if row.rules_on_top and row.strategy != StrategyName.RULES:
        price, applied, _ = apply_rules(price, ctx)
        d.reasons += applied
    proposed = price

    # --- step and daily limits (schedule switches are planned, so they skip the step limit) ----
    if not scheduled:
        max_step = row.max_step if row.max_step is not None else s.max_step
        price = guards.clamp_step(cur, price, max_step)
        price = guards.clamp_daily(price, hist.price_24h_ago, s.daily_limit)
        if price != proposed:
            d.reasons.append(f"ограничено шагом/суточным лимитом (хотели {guards.round_rub(proposed)})")

    # --- bounds: margin floor always wins ------------------------------------------------------
    eff_floor = _effective_floor(ctx, d, floor)
    price, bound = guards.apply_bounds(price, eff_floor, mrc_floor, row.floor, row.ceiling)
    if bound:
        d.reasons.append(f"сработал {bound}")
    if bound == "пол маржи" and proposed < eff_floor and cur >= floor:
        d.floor_hit = True
        d.alerts.append(f"упёрся в пол маржи {floor} (хотели {guards.round_rub(proposed)})")
    price = guards.round_rub(price)
    if price < eff_floor:  # rounding must never cross the floor
        price = eff_floor
    if d.min_price is not None:
        d.min_price = min(d.min_price, price)  # Ozon min_price may not exceed the price

    d.margin_after = margin(price, unit)
    if guards.below_min_delta(cur, price, s):
        # still fix a missing/old min_price or auto-actions even without a price change
        d.status = Status.SKIP
        return d

    d.new_price = price
    d.old_price, note = guards.old_price_for(price, row.old_price_pct, ctx.price.price.old_price, s)
    if note:
        d.reasons.append(note)

    if guards.hourly_limit_reached(hist.changes_last_hour, hourly_limit):
        d.status = Status.BLOCKED
        d.reasons.append(f"лимит Ozon: {hourly_limit} изменений цены в час")
        return d
    if not scheduled and guards.is_anomaly(price, hist.yesterday_price, s.anomaly):
        d.status = Status.PENDING
        d.reasons.append(f"отличие от вчерашней цены {hist.yesterday_price} больше {s.anomaly:.0%}")
        return d
    d.status = Status.CHANGE
    return d
