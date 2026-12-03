"""Pure safety functions. No I/O: the engine passes history numbers in."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from app.sheets.reader import GlobalSettings

D1 = Decimal(1)


def round_rub(p: Decimal) -> Decimal:
    return p.quantize(D1, rounding=ROUND_HALF_UP)


def clamp_step(current: Decimal, proposed: Decimal, max_step: Decimal) -> Decimal:
    lo, hi = current * (1 - max_step), current * (1 + max_step)
    return min(max(proposed, lo), hi)


def clamp_daily(proposed: Decimal, price_24h_ago: Decimal | None, limit: Decimal) -> Decimal:
    if not price_24h_ago:
        return proposed
    return clamp_step(price_24h_ago, proposed, limit)


def mrc_price_floor(mrc: Decimal | None, current: Decimal, buyer_price: Decimal) -> Decimal | None:
    """Price below which the buyer price would drop under MRC (seller's own discount kept in rubles)."""
    if not mrc:
        return None
    return mrc + max(Decimal(0), current - buyer_price)


def apply_bounds(
    x: Decimal,
    margin_floor: Decimal | None,
    mrc_floor: Decimal | None,
    manual_floor: Decimal | None,
    ceiling: Decimal | None,
) -> tuple[Decimal, str | None]:
    """Manual floor < ceiling < hard floors (margin, MRC). Returns (price, which bound decided)."""
    why = None
    if manual_floor and x < manual_floor:
        x, why = manual_floor, "ручной пол"
    if ceiling and x > ceiling:
        x, why = ceiling, "потолок"
    hard = max([f for f in (margin_floor, mrc_floor) if f], default=None)
    if hard and x < hard:
        x = hard
        why = "пол маржи" if hard == margin_floor else "МРЦ"
    return x, why


def below_min_delta(current: Decimal, new: Decimal, s: GlobalSettings) -> bool:
    d = abs(new - current)
    return d < s.min_delta_rub or (current > 0 and d / current < s.min_delta_pct)


def required_old_gap(price: Decimal, s: GlobalSettings) -> Decimal:
    """Minimal old_price - price difference (Ozon rule; thresholds are settings, verify in Ozon KB)."""
    if price < 400:
        return s.old_price_lt400_rub
    if price <= 10000:
        return price * s.old_price_mid_pct
    return s.old_price_gt10k_rub


def old_price_for(
    new_price: Decimal, pct: Decimal | None, current_old: Decimal | None, s: GlobalSettings
) -> tuple[Decimal | None, str | None]:
    """(value to send or None = don't touch, note). 0 resets the crossed-out price."""
    gap = required_old_gap(new_price, s)
    if pct is not None and pct > 0:
        old = round_rub(max(new_price * (1 + pct), new_price + gap))
        return old, None
    if current_old and current_old > 0 and current_old - new_price < gap:
        return Decimal(0), f"зачёркнутая {current_old} слишком близко к новой цене — сброшена"
    return None, None


def is_anomaly(new: Decimal, yesterday: Decimal | None, threshold: Decimal) -> bool:
    return bool(yesterday) and abs(new - yesterday) / yesterday > threshold


def hourly_limit_reached(changes_last_hour: int, limit: int) -> bool:
    return changes_last_hour >= limit
