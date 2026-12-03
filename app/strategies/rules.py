"""«Правила»: owner-defined conditions → price modifiers, applied in priority order (all matching rules)."""

from __future__ import annotations

from decimal import Decimal

from app.sheets.reader import RuleRow
from app.sheets.schema import RuleAction, RuleCondition
from app.strategies.base import ProductContext, Proposal

WEEKDAYS = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}
INF = Decimal("Infinity")


def metrics(ctx: ProductContext) -> dict[str, Decimal | None]:
    stock = Decimal(ctx.stock.available) if ctx.stock else None
    s = ctx.sales
    avg7 = (s.sales_7d / 7) if s else None
    avg30 = (s.sales_30d / 30) if s else None

    def days(avg):
        if stock is None or avg is None:
            return None
        return INF if avg == 0 else stock / avg

    return {
        "stock": stock,
        "sales7": s.sales_7d if s else None,
        "days_of_stock": days(avg7),  # by the last 7 days pace
        "turnover": days(avg30),  # days, by the 30 days pace
    }


def matches(rule: RuleRow, ctx: ProductContext, m: dict) -> bool | None:
    """True/False, or None when the metric is unavailable (rule skipped)."""
    c = rule.condition
    if c == RuleCondition.WEEKDAY:
        days = {WEEKDAYS[d.strip()[:2]] for d in rule.value.lower().split(",") if d.strip()[:2] in WEEKDAYS}
        return ctx.now.weekday() in days
    try:
        v = Decimal(rule.value.replace(",", ".").replace(" ", ""))
    except Exception:
        return None
    key, op = {
        RuleCondition.STOCK_LT: ("stock", "<"),
        RuleCondition.STOCK_GT: ("stock", ">"),
        RuleCondition.DAYS_OF_STOCK_LT: ("days_of_stock", "<"),
        RuleCondition.SALES7_LT: ("sales7", "<"),
        RuleCondition.SALES7_GT: ("sales7", ">"),
        RuleCondition.TURNOVER_GT: ("turnover", ">"),
    }[c]
    x = m[key]
    if x is None:
        return None
    return x < v if op == "<" else x > v


def apply_action(price: Decimal, rule: RuleRow) -> Decimal:
    v = rule.action_value
    return {
        RuleAction.PLUS_PCT: lambda: price * (1 + v / 100),
        RuleAction.MINUS_PCT: lambda: price * (1 - v / 100),
        RuleAction.PLUS_RUB: lambda: price + v,
        RuleAction.MINUS_RUB: lambda: price - v,
        RuleAction.SET: lambda: v,
    }[rule.action]()


def apply_rules(base: Decimal, ctx: ProductContext) -> tuple[Decimal, list[str], list[str]]:
    """Returns (price, applied descriptions, skipped-for-no-data descriptions)."""
    m = metrics(ctx)
    price, applied, skipped = base, [], []
    for r in ctx.rules:
        if not r.active:
            continue
        ok = matches(r, ctx, m)
        label = f"правило {r.id}: {r.condition.value} {r.value} → {r.action.value} {r.action_value}"
        if ok is None:
            skipped.append(label)
        elif ok:
            price = apply_action(price, r)
            applied.append(label)
    return price, applied, skipped


class RulesStrategy:
    name = "Правила"

    def propose(self, ctx: ProductContext) -> Proposal:
        price, applied, skipped = apply_rules(ctx.current, ctx)
        alert = f"нет данных для: {'; '.join(skipped)}" if skipped and not applied else None
        if not applied:
            return Proposal(None, "ни одно правило не сработало", alert=alert)
        return Proposal(price, "; ".join(applied), alert=alert)
