"""Reads the whole config sheet every cycle into typed objects.

A bad row never breaks the cycle: it is skipped and reported in SheetConfig.errors.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal, InvalidOperation
from typing import Any

from app.engine.economics import Scheme, TaxMode
from app.sheets.backend import SheetBackend
from app.sheets.schema import (
    COMPETITORS,
    CROSS,
    MARGIN,
    RULES,
    SCHEDULE,
    SETTINGS,
    SETTINGS_ITEMS,
    STRATEGIES,
    CompetitorMode,
    CrossSource,
    Kind,
    Mode,
    RuleAction,
    RuleCondition,
    SheetSpec,
    StepUnit,
    StrategyName,
)


class CellError(ValueError):
    pass


# ---------- cell parsers ----------------------------------------------------------------------
def p_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def p_num(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise CellError(f"ожидалось число, получено {v!r}")
    if isinstance(v, int | float):
        return Decimal(str(v))
    s = re.sub(r"[\s ₽руб.]+$", "", str(v).strip()).replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation as e:
        raise CellError(f"не число: {v!r}") from e


def p_pct(v: Any) -> Decimal | None:
    """Fraction. Accepts 0.2, '20%', '20' (>1 is treated as percent)."""
    if isinstance(v, str) and v.strip().endswith("%"):
        n = p_num(v.strip()[:-1])
        return None if n is None else n / 100
    n = p_num(v)
    if n is None:
        return None
    return n / 100 if abs(n) > 1 else n


def p_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return p_text(v).upper() in ("TRUE", "ИСТИНА", "1", "ДА", "YES", "✓")


def p_enum(v: Any, enum, default=None):
    s = p_text(v)
    if not s:
        return default
    for e in enum:
        if e.value.lower() == s.lower():
            return e
    raise CellError(f"недопустимое значение {s!r}")


def p_time(v: Any) -> time | None:
    if v is None or v == "":
        return None
    if isinstance(v, int | float) and not isinstance(v, bool):
        mins = round(float(v) % 1 * 24 * 60)
        return time(min(mins // 60, 23), mins % 60)
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", p_text(v))
    if not m:
        raise CellError(f"время в формате ЧЧ:ММ, получено {v!r}")
    return time(int(m.group(1)), int(m.group(2)))


# ---------- typed rows ------------------------------------------------------------------------
@dataclass
class GlobalSettings:
    mode: Mode = Mode.DRY_RUN
    enabled: bool = True
    interval_min: int = 10
    tg_chat_id: str = ""
    default_tax: TaxMode = TaxMode.USN15
    default_scheme: Scheme = Scheme.BOTH
    max_step: Decimal = Decimal("0.05")
    daily_limit: Decimal = Decimal("0.15")
    anomaly: Decimal = Decimal("0.30")
    min_delta_rub: Decimal = Decimal(1)
    min_delta_pct: Decimal = Decimal("0.005")
    acquiring_pct: Decimal = Decimal("0.013")
    packaging_pct: Decimal = Decimal("0.02")
    losses_pct: Decimal = Decimal("0.05")
    returns_pct: Decimal = Decimal("0.12")
    default_drr: Decimal = Decimal(0)
    default_buyout: Decimal = Decimal(1)
    default_min_margin: Decimal = Decimal("0.08")
    default_target_margin: Decimal | None = None
    mrc_disable_auto_actions: bool = True
    floor_raise_mode: str = "постепенно"
    floor_raise_daily_pct: Decimal = Decimal("0.01")
    no_raise_drr_below: Decimal = Decimal("0.05")
    set_min_price: bool = True
    old_price_lt400_rub: Decimal = Decimal(20)
    old_price_mid_pct: Decimal = Decimal("0.05")
    old_price_gt10k_rub: Decimal = Decimal(500)
    competitor_index: str = "ozon_index_data"


@dataclass
class MarginRow:
    row: int
    offer_id: str
    sku: int | None
    name: str
    cost: Decimal | None
    packaging: Decimal
    inbound: Decimal
    other: Decimal
    tax: TaxMode
    scheme: Scheme
    target_margin: Decimal | None
    min_margin: Decimal | None
    storage: Decimal = Decimal(0)
    drr: Decimal | None = None
    buyout: Decimal | None = None
    role: str = ""
    abc: str = ""

    @property
    def own_costs(self) -> Decimal | None:
        return None if self.cost is None else self.cost + self.packaging + self.inbound + self.other


@dataclass
class StrategyRow:
    offer_id: str
    active: bool
    strategy: StrategyName
    mrc: Decimal | None = None
    cross_group: str = ""
    rules_on_top: bool = False
    schedule_on_top: bool = False
    floor: Decimal | None = None
    ceiling: Decimal | None = None
    max_step: Decimal | None = None
    old_price_pct: Decimal | None = None
    comment: str = ""


@dataclass
class RuleRow:
    id: str
    target: str
    condition: RuleCondition
    value: str
    action: RuleAction
    action_value: Decimal
    priority: int
    active: bool


@dataclass
class ScheduleRow:
    offer_id: str
    days: str
    time_from: time | None
    time_to: time | None
    value: str
    active: bool


@dataclass
class CompetitorRow:
    offer_id: str
    mode: CompetitorMode
    step: Decimal
    unit: StepUnit
    active: bool


@dataclass
class CrossRow:
    group: str
    offer_id: str
    reference: Decimal | None
    source: CrossSource
    tolerance: Decimal
    active: bool


@dataclass
class SheetConfig:
    settings: GlobalSettings = field(default_factory=GlobalSettings)
    margins: dict[str, MarginRow] = field(default_factory=dict)
    strategies: dict[str, StrategyRow] = field(default_factory=dict)
    rules: list[RuleRow] = field(default_factory=list)
    schedule: list[ScheduleRow] = field(default_factory=list)
    competitors: dict[str, CompetitorRow] = field(default_factory=dict)
    cross: list[CrossRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---------- reader ----------------------------------------------------------------------------
def _rows(backend: SheetBackend, spec: SheetSpec, errors: list[str]):
    """Yield (row_index, {key: raw}) mapping columns by header text."""
    data = backend.read(spec.title)
    if not data:
        errors.append(f"Лист «{spec.title}» пуст или отсутствует")
        return
    header = [p_text(h) for h in data[0]]
    pos = {}
    for c in spec.cols:
        if c.header in header:
            pos[c.key] = header.index(c.header)
        elif c.kind != Kind.FORMULA and not c.hidden:
            errors.append(f"«{spec.title}»: нет колонки «{c.header}»")
    for i, raw in enumerate(data[1:], start=1):
        rec = {k: (raw[j] if j < len(raw) else "") for k, j in pos.items()}
        if all(p_text(rec.get(k)) == "" for k in rec if k not in ("min_price", "target_price")):
            continue
        yield i, rec


def _guard(errors: list[str], spec: SheetSpec, row: int, fn):
    try:
        return fn()
    except (CellError, KeyError, ValueError) as e:
        errors.append(f"«{spec.title}», строка {row + 1}: {e}")
        return None


def read_config(backend: SheetBackend) -> SheetConfig:
    cfg = SheetConfig()
    err = cfg.errors

    # Настройки
    by_key = {}
    for i, r in _rows(backend, SETTINGS, err):
        by_key[p_text(r.get("key"))] = (i, r.get("value"))
    gs = cfg.settings
    for s in SETTINGS_ITEMS:
        if s.key not in by_key:
            continue
        i, v = by_key[s.key]
        default = getattr(gs, s.key)

        def conv(s=s, v=v, default=default):
            if p_text(v) == "" and s.kind != Kind.BOOL:
                return default
            if s.kind == Kind.BOOL:
                return p_bool(v)
            if s.kind == Kind.PCT:
                return p_pct(v)
            if s.kind == Kind.NUM:
                n = p_num(v)
                return int(n) if isinstance(default, int) else n
            if s.kind == Kind.ENUM and isinstance(default, Mode | TaxMode | Scheme):
                return p_enum(v, type(default), default)
            return p_text(v)

        val = _guard(err, SETTINGS, i, conv)
        if val is not None:
            setattr(gs, s.key, val)
    gs.interval_min = max(5, gs.interval_min)

    # Маржа
    for i, r in _rows(backend, MARGIN, err):

        def mk(i=i, r=r):
            oid = p_text(r["offer_id"])
            if not oid:
                raise CellError("пустой offer_id")
            sku = p_num(r.get("sku"))
            return MarginRow(
                row=i,
                offer_id=oid,
                sku=int(sku) if sku else None,
                name=p_text(r.get("name")),
                cost=p_num(r.get("cost")),
                packaging=p_num(r.get("packaging")) or Decimal(0),
                inbound=p_num(r.get("inbound")) or Decimal(0),
                other=p_num(r.get("other")) or Decimal(0),
                tax=p_enum(r.get("tax"), TaxMode, gs.default_tax),
                scheme=p_enum(r.get("scheme"), Scheme, gs.default_scheme),
                target_margin=p_pct(r.get("target_margin")),
                min_margin=p_pct(r.get("min_margin")),
                storage=p_num(r.get("storage")) or Decimal(0),
                drr=p_pct(r.get("drr")),
                buyout=p_pct(r.get("buyout")),
                role=p_text(r.get("role")),
                abc=p_text(r.get("abc")),
            )

        m = _guard(err, MARGIN, i, mk)
        if m:
            if m.offer_id in cfg.margins:
                err.append(f"«Маржа»: offer_id {m.offer_id} повторяется, взята первая строка")
            else:
                cfg.margins[m.offer_id] = m

    # Стратегии
    for i, r in _rows(backend, STRATEGIES, err):

        def mk(r=r):
            oid = p_text(r["offer_id"])
            if not oid:
                raise CellError("пустой offer_id")
            st = p_enum(r.get("strategy"), StrategyName)
            if st is None:
                raise CellError("не выбрана стратегия")
            return StrategyRow(
                offer_id=oid,
                active=p_bool(r.get("active")),
                strategy=st,
                mrc=p_num(r.get("mrc")),
                cross_group=p_text(r.get("cross_group")),
                rules_on_top=p_bool(r.get("rules_on_top")),
                schedule_on_top=p_bool(r.get("schedule_on_top")),
                floor=p_num(r.get("floor")),
                ceiling=p_num(r.get("ceiling")),
                max_step=p_pct(r.get("max_step")),
                old_price_pct=p_pct(r.get("old_price_pct")),
                comment=p_text(r.get("comment")),
            )

        s = _guard(err, STRATEGIES, i, mk)
        if s:
            if s.offer_id in cfg.strategies:
                err.append(f"«Стратегии»: offer_id {s.offer_id} повторяется, взята первая строка")
            else:
                cfg.strategies[s.offer_id] = s

    # Правила
    for i, r in _rows(backend, RULES, err):

        def mk(i=i, r=r):
            cond = p_enum(r.get("condition"), RuleCondition)
            act = p_enum(r.get("action"), RuleAction)
            av = p_num(r.get("action_value"))
            if cond is None or act is None or av is None:
                raise CellError("нужны условие, действие и значение действия")
            return RuleRow(
                id=p_text(r.get("id")) or str(i),
                target=p_text(r.get("target")),
                condition=cond,
                value=p_text(r.get("value")),
                action=act,
                action_value=av,
                priority=int(p_num(r.get("priority")) or 100),
                active=p_bool(r.get("active")),
            )

        rr = _guard(err, RULES, i, mk)
        if rr:
            cfg.rules.append(rr)
    cfg.rules.sort(key=lambda x: x.priority)

    # Карта цен
    for i, r in _rows(backend, SCHEDULE, err):

        def mk(r=r):
            return ScheduleRow(
                offer_id=p_text(r["offer_id"]),
                days=p_text(r.get("days")).lower(),
                time_from=p_time(r.get("time_from")),
                time_to=p_time(r.get("time_to")),
                value=p_text(r.get("value")),
                active=p_bool(r.get("active")),
            )

        sr = _guard(err, SCHEDULE, i, mk)
        if sr and sr.offer_id:
            cfg.schedule.append(sr)

    # Конкуренты
    for i, r in _rows(backend, COMPETITORS, err):

        def mk(r=r):
            mode = p_enum(r.get("mode"), CompetitorMode)
            if mode is None:
                raise CellError("не выбран режим")
            return CompetitorRow(
                offer_id=p_text(r["offer_id"]),
                mode=mode,
                step=p_num(r.get("step")) or Decimal(0),
                unit=p_enum(r.get("unit"), StepUnit, StepUnit.RUB),
                active=p_bool(r.get("active")),
            )

        cr = _guard(err, COMPETITORS, i, mk)
        if cr and cr.offer_id:
            cfg.competitors[cr.offer_id] = cr

    # Кросс-цены
    for i, r in _rows(backend, CROSS, err):

        def mk(r=r):
            return CrossRow(
                group=p_text(r.get("group")),
                offer_id=p_text(r.get("offer_id")),
                reference=p_num(r.get("reference")),
                source=p_enum(r.get("source"), CrossSource, CrossSource.MANUAL),
                tolerance=p_pct(r.get("tolerance")) or Decimal(0),
                active=p_bool(r.get("active")),
            )

        x = _guard(err, CROSS, i, mk)
        if x and (x.group or x.offer_id):
            cfg.cross.append(x)

    return cfg
