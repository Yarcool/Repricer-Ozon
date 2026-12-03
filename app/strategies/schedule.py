"""«Карта цен»: scheduled prices (Europe/Moscow). After a period ends the price returns to the base.

Value: absolute («1490») or relative to the base («-10%», «+5%»).
Days: «ежедневно» / empty, a date («2026-12-31» or «31.12.2026»), or weekdays («пн,ср,пт»).
Window crossing midnight (22:00–06:00) belongs to the day it starts.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from datetime import time as dtime
from decimal import Decimal

from app.sheets.reader import ScheduleRow
from app.strategies.base import ProductContext, Proposal
from app.strategies.rules import WEEKDAYS

STATE_BASE = "schedule_base"


def _day_matches(days: str, d: date) -> bool:
    days = days.strip().lower()
    if days in ("", "ежедневно", "каждый день", "все"):
        return True
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", days) or None
    if m:
        return d == date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", days)
    if m:
        return d == date(int(m[3]), int(m[2]), int(m[1]))
    wd = {WEEKDAYS[x.strip()[:2]] for x in days.split(",") if x.strip()[:2] in WEEKDAYS}
    return d.weekday() in wd


def is_active(row: ScheduleRow, now: datetime) -> bool:
    if not row.active:
        return False
    t0, t = row.time_from or dtime(0, 0), now.time()
    if row.time_to is None:  # until end of day
        return _day_matches(row.days, now.date()) and t >= t0
    t1 = row.time_to
    if t0 < t1:
        return _day_matches(row.days, now.date()) and t0 <= t < t1
    # overnight window (22:00–06:00)
    if t >= t0:
        return _day_matches(row.days, now.date())
    if t < t1:
        return _day_matches(row.days, (now - timedelta(days=1)).date())
    return False


def scheduled_price(value: str, base: Decimal) -> Decimal | None:
    v = value.replace(" ", "").replace(",", ".")
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)%", v)
    if m:
        return base * (1 + Decimal(m[1]) / 100)
    try:
        return Decimal(v)
    except Exception:
        return None


def active_entry(ctx: ProductContext) -> ScheduleRow | None:
    for r in ctx.schedule:
        if is_active(r, ctx.now):
            return r
    return None


def apply_schedule(base: Decimal, ctx: ProductContext) -> tuple[Decimal, str | None]:
    """On top of another strategy: base is that strategy's output; no state needed."""
    e = active_entry(ctx)
    if not e:
        return base, None
    p = scheduled_price(e.value, base)
    if p is None:
        return base, f"карта цен: не понял значение «{e.value}»"
    return p, f"карта цен {e.days} {e.time_from or ''}–{e.time_to or ''}: {e.value}"


class ScheduleStrategy:
    """As the main strategy: remembers the pre-schedule price and returns to it afterwards."""

    name = "Карта цен"

    def propose(self, ctx: ProductContext) -> Proposal:
        e = active_entry(ctx)
        saved = ctx.state.get(STATE_BASE)
        if e:
            base = Decimal(saved) if saved else ctx.current
            if not saved:
                ctx.state[STATE_BASE] = str(ctx.current)
            p = scheduled_price(e.value, base)
            if p is None:
                return Proposal(None, f"не понял значение «{e.value}»", alert="карта цен: ошибка значения")
            return Proposal(
                p, f"период {e.days} {e.time_from or ''}–{e.time_to or ''}: {e.value} (база {base})"
            )
        if saved:
            ctx.state.pop(STATE_BASE, None)
            return Proposal(Decimal(saved), f"период закончился, возврат к базовой {saved}")
        return Proposal(None, "нет активного периода")
