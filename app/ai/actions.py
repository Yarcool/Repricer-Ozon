"""What Claude may PROPOSE. Validated here by deterministic code, executed only after the owner's
«Подтвердить» button. Claude never changes prices: it can only edit settings that the engine reads,
or press the same controls the owner has (stop, mode, rollback). The engine and its guards decide prices.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.sheets.schema import MARGIN, STRATEGIES, StrategyName

ActionType = Literal[
    "set_min_margin", "set_target_margin", "set_drr", "set_cost",
    "set_strategy", "set_active", "set_floor", "set_ceiling", "set_mrc",
    "set_setting", "stop", "resume", "dry_run", "live", "rollback", "run",
]  # fmt: skip

# global settings Claude may propose to change (mode is changed only via dry_run/live actions)
SETTING_KEYS = {
    "interval_min": ("NUM", Decimal(5), Decimal(1440)),
    "max_step": ("PCT", Decimal("0.005"), Decimal("0.3")),
    "daily_limit": ("PCT", Decimal("0.01"), Decimal("0.5")),
    "anomaly": ("PCT", Decimal("0.05"), Decimal("1")),
    "default_min_margin": ("PCT", Decimal(0), Decimal("0.6")),
    "default_target_margin": ("PCT", Decimal(0), Decimal("0.8")),
    "default_drr": ("PCT", Decimal(0), Decimal("0.6")),
    "floor_raise_daily_pct": ("PCT", Decimal("0.001"), Decimal("0.1")),
    "no_raise_drr_below": ("PCT", Decimal(0), Decimal("0.5")),
}


class AiAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: ActionType
    offer_id: str | None = None
    value: str | float | int | bool | None = None
    key: str | None = None


class Invalid(ValueError):
    pass


def _num(v, lo: Decimal | None = None, hi: Decimal | None = None) -> Decimal:
    try:
        d = Decimal(str(v).replace(",", ".").replace("%", "").strip())
    except (InvalidOperation, AttributeError) as e:
        raise Invalid(f"не число: {v!r}") from e
    if lo is not None and d < lo or hi is not None and d > hi:
        raise Invalid(f"{d} вне допустимого диапазона {lo}…{hi}")
    return d


def _pct(v, lo: Decimal, hi: Decimal) -> Decimal:
    s = str(v).strip()
    d = _num(s)
    if s.endswith("%") or d > 1:
        d = d / 100
    if d < lo or d > hi:
        raise Invalid(f"{d:.1%} вне диапазона {lo:.0%}…{hi:.0%}")
    return d


class Validated(BaseModel):
    """A checked action: where to write, what, and a human description for the confirm message."""

    action: AiAction
    sheet: str | None = None  # MARGIN / STRATEGIES title, or "settings"
    cells: dict[str, object] = {}
    text: str


def validate(a: AiAction, known_offers: set[str]) -> Validated:
    t = a.type
    if t in ("stop", "resume", "run", "dry_run", "live"):
        txt = {
            "stop": "⛔ остановить изменения цен",
            "resume": "▶️ запустить изменения цен",
            "run": "🔄 запустить цикл сейчас",
            "dry_run": "🧪 включить тестовый режим",
            "live": "✅ включить БОЕВОЙ режим (цены уходят в Ozon)",
        }[t]
        return Validated(action=a, text=txt)
    if t == "rollback":
        h = _num(a.value, Decimal(1), Decimal(72))
        return Validated(action=a, cells={"hours": float(h)}, text=f"↩️ откатить цены на {h} ч назад")
    if t == "set_setting":
        if a.key not in SETTING_KEYS:
            raise Invalid(f"настройку «{a.key}» менять через ассистента нельзя")
        kind, lo, hi = SETTING_KEYS[a.key]
        v = _pct(a.value, lo, hi) if kind == "PCT" else _num(a.value, lo, hi)
        shown = f"{v:.1%}" if kind == "PCT" else f"{v}"
        return Validated(
            action=a, sheet="settings", cells={a.key: v}, text=f"⚙️ «Настройки»: {a.key} = {shown}"
        )

    oid = (a.offer_id or "").strip()
    if oid not in known_offers:
        raise Invalid(f"товар {oid or '?'} не найден")
    if t in ("set_min_margin", "set_target_margin", "set_drr"):
        key = {"set_min_margin": "min_margin", "set_target_margin": "target_margin", "set_drr": "drr"}[t]
        label = {"min_margin": "мин. маржа", "target_margin": "целевая маржа", "drr": "ДРР"}[key]
        if a.value in (None, ""):
            return Validated(action=a, sheet=MARGIN.title, cells={key: ""}, text=f"{oid}: {label} — очистить")
        v = _pct(a.value, Decimal(0), Decimal("0.8"))
        return Validated(action=a, sheet=MARGIN.title, cells={key: v}, text=f"{oid}: {label} = {v:.1%}")
    if t == "set_cost":
        v = _num(a.value, Decimal("0.01"), Decimal(10_000_000))
        return Validated(
            action=a, sheet=MARGIN.title, cells={"cost": v}, text=f"{oid}: себестоимость = {v} ₽"
        )
    if t == "set_strategy":
        names = {s.value.lower(): s for s in StrategyName}
        st = names.get(str(a.value).strip().lower())
        if st is None:
            raise Invalid(f"нет стратегии «{a.value}»")
        return Validated(action=a, sheet=STRATEGIES.title, cells={"strategy": st.value},
                         text=f"{oid}: стратегия «{st.value}»")  # fmt: skip
    if t == "set_active":
        on = str(a.value).strip().lower() in ("true", "1", "да", "on", "вкл")
        return Validated(action=a, sheet=STRATEGIES.title, cells={"active": on},
                         text=f"{oid}: {'включить' if on else 'выключить'} управление ценой")  # fmt: skip
    if t in ("set_floor", "set_ceiling", "set_mrc"):
        key = {"set_floor": "floor", "set_ceiling": "ceiling", "set_mrc": "mrc"}[t]
        label = {"floor": "ручной пол", "ceiling": "потолок", "mrc": "МРЦ"}[key]
        if a.value in (None, ""):
            return Validated(
                action=a, sheet=STRATEGIES.title, cells={key: ""}, text=f"{oid}: {label} — очистить"
            )
        v = _num(a.value, Decimal(1), Decimal(10_000_000))
        return Validated(action=a, sheet=STRATEGIES.title, cells={key: v}, text=f"{oid}: {label} = {v} ₽")
    raise Invalid(f"неизвестное действие {t}")
