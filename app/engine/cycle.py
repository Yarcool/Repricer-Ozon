"""One repricing cycle: sheet → Ozon → decide → (send) → DB history → sheet log → Telegram.

Only this module sends prices to Ozon, and only values produced by engine/calculator.py
(or an owner-approved/rollback price re-checked against the margin floor).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import delete, func, select

from app import state
from app.config import MSK
from app.db.models import Approval, ChangeStatus, Cycle, PriceChange, PriceSnapshot, Product, utcnow
from app.db.session import Database
from app.engine import guards
from app.engine.calculator import Decision, History, Status, decide
from app.engine.economics import IMPOSSIBLE, margin, price_for_margin
from app.engine.unit_inputs import BuiltInputs, _pct, build_unit, buyout_from_sales
from app.notify import Notifier
from app.ozon import actions as ozon_actions
from app.ozon.analytics import aggregate, fetch_sales, window
from app.ozon.client import OzonClient, OzonError
from app.ozon.models import PriceInfo, PriceUpdate, SalesRow
from app.ozon.prices import fetch_prices, import_prices
from app.ozon.products import list_products, product_names
from app.ozon.stocks import fetch_stocks
from app.sheets.backend import SheetBackend
from app.sheets.reader import GlobalSettings, MarginRow, RuleRow, SheetConfig, read_config
from app.sheets.schema import LogStatus, Mode
from app.sheets.writer import LogEntry, ServiceData, write_log, write_service
from app.strategies.base import ProductContext

log = logging.getLogger(__name__)

SALES_TTL = timedelta(hours=1)
ACTIONS_TTL = timedelta(hours=1)
APPROVAL_TTL = timedelta(hours=12)
SNAPSHOT_KEEP = timedelta(days=35)
ALL_TARGETS = {"", "*", "все", "всё", "all"}


def aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive UTC datetimes."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass
class CycleReport:
    cycle_id: int | None = None
    mode: str = "dry_run"
    status: str = "ok"  # ok | stopped | failed
    started: datetime | None = None
    n_products: int = 0
    n_active: int = 0
    n_changed: int = 0
    n_pending: int = 0
    n_blocked: int = 0
    n_errors: int = 0
    n_new_products: int = 0
    interval_min: int = 10
    message: str = ""
    sheet_errors: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "ts": (self.started or utcnow()).isoformat(),
            "mode": self.mode,
            "status": self.status,
            "products": self.n_products,
            "active": self.n_active,
            "changed": self.n_changed,
            "pending": self.n_pending,
            "blocked": self.n_blocked,
            "errors": self.n_errors,
            "message": self.message,
        }


@dataclass
class Outgoing:
    """One price update to send (or to log as dry-run)."""

    offer_id: str
    update: PriceUpdate
    change: PriceChange
    log: LogEntry | None
    approval: Approval | None = None


def rules_for(rules: list[RuleRow], offer_id: str, group: str, m: MarginRow | None) -> list[RuleRow]:
    """«offer_id или группа»: offer_id, cross-group, role or ABC class from «Маржа», or «все»."""
    keys = {offer_id.lower(), group.lower()}
    if m:
        keys |= {m.role.lower(), m.abc.lower()}
    keys.discard("")
    out = []
    for r in rules:
        t = r.target.strip().lower()
        targets = {x.strip() for x in t.split(",")} if t else {""}
        if targets & ALL_TARGETS or targets & keys:
            out.append(r)
    return out


def _dummy_margin(oid: str, gs: GlobalSettings) -> MarginRow:
    return MarginRow(
        row=0,
        offer_id=oid,
        sku=None,
        name="",
        cost=Decimal(0),
        packaging=Decimal(0),
        inbound=Decimal(0),
        other=Decimal(0),
        tax=gs.default_tax,
        scheme=gs.default_scheme,
        target_margin=None,
        min_margin=None,
    )


def min_margin_of(m: MarginRow | None, gs: GlobalSettings) -> Decimal:
    v = m.min_margin if m else None
    return gs.default_min_margin if v is None else v


class Engine:
    def __init__(
        self,
        db: Database,
        ozon: OzonClient,
        sheet: SheetBackend,
        notifier: Notifier,
        hourly_limit: int = 10,
        clock: Callable[[], datetime] = lambda: datetime.now(MSK),
    ):
        self.db, self.ozon, self.sheet, self.notifier = db, ozon, sheet, notifier
        self.hourly_limit = hourly_limit
        self.clock = clock

    # ------------------------------------------------------------------------------------------
    async def run_cycle(self) -> CycleReport:
        now = self.clock()
        rep = CycleReport(started=now)
        cfg = await asyncio.to_thread(read_config, self.sheet)
        gs = cfg.settings
        rep.interval_min, rep.sheet_errors = gs.interval_min, cfg.errors
        await self._notify_sheet_errors(cfg.errors)

        with self.db.session() as s:
            stopped = state.get(s, state.STOPPED) == "1"
            override = state.get(s, state.MODE_OVERRIDE)
        live = state.effective_live(gs.mode == Mode.LIVE, override)
        rep.mode = "live" if live else "dry_run"

        if stopped or not gs.enabled:
            rep.status = "stopped"
            rep.message = "остановлено командой /stop" if stopped else "выключено в «Настройках»"
            self._save_summary(rep)
            log.info("Cycle skipped: %s", rep.message)
            return rep

        with self.db.session() as s:
            cyc = Cycle(mode=rep.mode, started_at=now)
            s.add(cyc)
            s.flush()
            rep.cycle_id = cyc.id
        try:
            await self._body(cfg, now, live, rep)
            rep.status = "ok"
        except Exception as e:  # the worker loop survives; the owner is told once per hour per error
            rep.status = "failed"
            rep.message = f"{type(e).__name__}: {e}"[:500]
            log.exception("Cycle failed")
            await self.notifier.send(
                f"⚠️ Ошибка цикла: {rep.message}",
                key=f"cycle_err:{type(e).__name__}:{str(e)[:80]}",
                window=timedelta(hours=1),
            )
        with self.db.session() as s:
            cyc = s.get(Cycle, rep.cycle_id)
            cyc.finished_at = utcnow()
            cyc.status = rep.status
            cyc.n_products, cyc.n_changed, cyc.n_errors = rep.n_products, rep.n_changed, rep.n_errors
            cyc.error = rep.message if rep.status == "failed" else None
        self._save_summary(rep)
        log.info("Cycle %s %s: %s", rep.cycle_id, rep.status, rep.summary())
        return rep

    def _save_summary(self, rep: CycleReport) -> None:
        with self.db.session() as s:
            state.put_json(s, state.LAST_CYCLE, rep.summary())

    # ------------------------------------------------------------------------------------------
    async def _body(self, cfg: SheetConfig, now: datetime, live: bool, rep: CycleReport) -> None:
        gs = cfg.settings
        refs = await list_products(self.ozon)
        by_oid = {r.offer_id: r for r in refs}
        offer_ids = list(by_oid)
        rep.n_products = len(offer_ids)
        prices = await fetch_prices(self.ozon, offer_ids)
        stocks = await fetch_stocks(self.ozon, offer_ids)
        sales_rows = await self._sales_rows(now)
        today = now.astimezone(MSK).date()
        metrics = aggregate(sales_rows, today)
        buyouts = self._buyouts(sales_rows, today)
        names = await self._sync_products(by_oid)

        with self.db.session() as s:
            p24 = self._prices_24h_ago(s, now)
            hourly = self._changes_last_hour(s, now)
            pstate = state.product_states(s)
            pending = self._open_pending(s)
            for oid, pi in prices.items():
                s.add(
                    PriceSnapshot(
                        cycle_id=rep.cycle_id,
                        offer_id=oid,
                        ts=now,
                        price=pi.price.price,
                        old_price=pi.price.old_price,
                        min_price=pi.price.min_price,
                        marketing_seller_price=pi.price.marketing_seller_price,
                        raw={"stock": stocks[oid].available if oid in stocks else None},
                    )
                )

        service: list[ServiceData] = []
        units: dict[str, BuiltInputs | None] = {}
        for oid, pi in prices.items():
            m = cfg.margins.get(oid)
            sku = by_oid[oid].sku or (m.sku if m else None)
            unit = build_unit(m, pi, gs, buyouts.get(sku)) if m else None
            units[oid] = unit
            shown = unit or build_unit(_dummy_margin(oid, gs), pi, gs, buyouts.get(sku))
            service.append(
                ServiceData(
                    offer_id=oid,
                    sku=sku,
                    name=names.get(oid, ""),
                    k_fbo=_pct(pi.commissions.sales_percent_fbo),
                    k_fbs=_pct(pi.commissions.sales_percent_fbs),
                    l_fbo=shown.unit.fbo.logistics.quantize(Decimal("0.01")),
                    l_fbs=shown.unit.fbs.logistics.quantize(Decimal("0.01")),
                    rate=shown.unit.price_rate.quantize(Decimal("0.0001")),
                    current_price=pi.price.price,
                    current_margin=margin(pi.price.price, unit.unit).quantize(Decimal("0.0001"))
                    if unit
                    else None,
                )
            )
        rep.n_new_products = await asyncio.to_thread(write_service, self.sheet, service, now)
        if rep.n_new_products:
            await self.notifier.send(
                f"🆕 В «Маржа» добавлено товаров: {rep.n_new_products}. Заполните себестоимость — "
                "без неё цены этих товаров не трогаются."
            )

        outgoing: list[Outgoing] = []
        handled: set[str] = set()
        new_alerts: list[str] = []
        sheet_log: list[LogEntry] = []

        # 1) owner's rollback request
        outgoing += self._rollback(cfg, now, prices, units, hourly, handled, rep)
        # 2) approved anomalies
        outgoing += self._approved(cfg, now, prices, units, hourly, handled)

        # 3) strategies
        for oid, pi in prices.items():
            row = cfg.strategies.get(oid)
            if oid in handled or row is None or not row.active:
                continue
            rep.n_active += 1
            m = cfg.margins.get(oid)
            sku = by_oid[oid].sku or (m.sku if m else None)
            pst = dict(pstate.get(oid, {}))
            ctx = ProductContext(
                offer_id=oid,
                now=now,
                price=pi,
                strategy=row,
                settings=gs,
                margin_row=m,
                unit=units[oid],
                stock=stocks.get(oid),
                sales=metrics.get(sku) if sku else None,
                rules=rules_for(cfg.rules, oid, row.cross_group, m),
                schedule=[x for x in cfg.schedule if x.offer_id == oid],
                competitor=cfg.competitors.get(oid),
                cross=[
                    x
                    for x in cfg.cross
                    if x.offer_id == oid or (row.cross_group and x.group == row.cross_group)
                ],
                state=pst,
            )
            hist = History(p24.get(oid), p24.get(oid), hourly.get(oid, 0))
            d = decide(ctx, hist, self.hourly_limit)
            pst["info"] = json.dumps(
                {
                    "ts": now.isoformat(),
                    "strategy": d.strategy,
                    "price": str(d.current),
                    "new": str(d.new_price) if d.new_price is not None else None,
                    "status": d.status.value,
                    "floor": str(d.margin_floor) if d.margin_floor is not None else None,
                    "margin": f"{d.margin_now:.4f}" if d.margin_now is not None else None,
                    "reason": d.reason[:500],
                    "alerts": d.alerts,
                },
                ensure_ascii=False,
            )
            label = f"{oid} {names.get(oid, '')[:40]}".strip()
            new_alerts += [f"{label}: {a}" for a in d.alerts if self._new_alert(oid, a)]

            if oid in pending and d.status in (Status.CHANGE, Status.PENDING):
                d.reasons.append("ждём решения по предыдущему изменению")
                d.status = Status.BLOCKED
            out = self._outgoing_for(d, pi, row.strategy.value, now, live)
            if out:
                outgoing.append(out)
                hourly[oid] = hourly.get(oid, 0) + 1
            elif d.status in (Status.BLOCKED, Status.SKIP) and d.new_price is not None:
                entry = self._entry(d, pi, LogStatus.BLOCKED, now)
                if self._log_once(pst, d, "blocked", today):
                    sheet_log.append(entry)
                rep.n_blocked += 1
            if not live and out and out.log:  # dry-run: log the same decision once a day, not every cycle
                if not self._log_once(pst, d, "dry", today):
                    out.log = None
            pstate[oid] = pst
            with self.db.session() as s:
                state.save_product_state(s, oid, pst)

        # 4) send / record
        await self._dispatch(outgoing, live, rep, names)
        sheet_log += [o.log for o in outgoing if o.log]
        await asyncio.to_thread(write_log, self.sheet, sheet_log)

        # 5) notifications and housekeeping
        await self._actions_check(cfg, now, by_oid, prices, units, new_alerts)
        if new_alerts:
            head = f"⚠️ Новые предупреждения ({len(new_alerts)}):\n"
            await self.notifier.send(head + "\n".join("• " + a for a in new_alerts[:40]))
        self._housekeeping(now)

    # ------------------------------------------------------------------------------------------
    def _outgoing_for(
        self, d: Decision, pi: PriceInfo, strategy: str, now: datetime, live: bool
    ) -> Outgoing | None:
        cur = pi.price.price
        oid = d.offer_id
        min_fix = (
            d.min_price is not None and abs((pi.price.min_price or Decimal(0)) - d.min_price) >= 1 and live
        )
        if d.status == Status.SKIP and (d.auto_action == "DISABLED" or min_fix):
            if not live:
                return None
            upd = PriceUpdate(
                offer_id=oid, price=cur, min_price=d.min_price, auto_action_enabled=d.auto_action
            )
            ch = self._change(d, pi, strategy, now, cur, ChangeStatus.APPLIED)
            ch.reason = "обновлены мин. цена / автоакции; " + d.reason
            return Outgoing(oid, upd, ch, None)
        if d.status == Status.CHANGE:
            upd = PriceUpdate(
                offer_id=oid,
                price=d.new_price,
                old_price=d.old_price,
                min_price=d.min_price,
                auto_action_enabled=d.auto_action,
            )
            st = ChangeStatus.APPLIED if live else ChangeStatus.DRY_RUN
            ch = self._change(d, pi, strategy, now, d.new_price, st)
            entry = self._entry(d, pi, LogStatus.APPLIED if live else LogStatus.DRY_RUN, now)
            return Outgoing(oid, upd, ch, entry)
        if d.status == Status.PENDING:
            ch = self._change(d, pi, strategy, now, d.new_price, ChangeStatus.PENDING)
            entry = self._entry(d, pi, LogStatus.PENDING, now)
            upd = PriceUpdate(
                offer_id=oid,
                price=d.new_price,
                old_price=d.old_price,
                min_price=d.min_price,
                auto_action_enabled=d.auto_action,
            )
            return Outgoing(oid, upd, ch, entry, approval=Approval() if live else None)
        return None

    @staticmethod
    def _change(d: Decision, pi: PriceInfo, strategy: str, now: datetime, new: Decimal, st: ChangeStatus):
        return PriceChange(
            offer_id=d.offer_id,
            ts=now,
            strategy=strategy,
            old_price=pi.price.price,
            new_price=new,
            new_old_price=d.old_price,
            new_min_price=d.min_price,
            buyer_price=pi.price.marketing_seller_price,
            margin_pct=(d.margin_after * 100).quantize(Decimal("0.01"))
            if d.margin_after is not None
            else None,
            reason=d.reason[:2000],
            status=st,
        )

    @staticmethod
    def _entry(d: Decision, pi: PriceInfo, status: LogStatus, now: datetime) -> LogEntry:
        return LogEntry(
            ts=now,
            offer_id=d.offer_id,
            strategy=d.strategy,
            old_price=pi.price.price,
            new_price=d.new_price,
            buyer_price=pi.price.marketing_seller_price,
            margin=d.margin_after,
            reason=d.reason,
            status=status.value,
        )

    @staticmethod
    def _log_once(pst: dict[str, str], d: Decision, kind: str, today: date) -> bool:
        sig = f"{kind}|{d.new_price}|{today.isoformat()}"
        if pst.get("log_sig") == sig:
            return False
        pst["log_sig"] = sig
        return True

    def _new_alert(self, oid: str, alert: str) -> bool:
        return not self.notifier._seen(f"alert:{oid}:{alert[:100]}", timedelta(hours=24))

    async def _notify_sheet_errors(self, errors: list[str]) -> None:
        fresh = [e for e in errors if not self.notifier._seen(f"sheet:{e[:140]}", timedelta(hours=24))]
        if fresh:
            text = "\n".join("• " + e for e in fresh[:30])
            await self.notifier.send("📋 Ошибки в таблице (строки пропущены):\n" + text)

    # ------------------------------------------------------------------------------------------
    async def _dispatch(self, outgoing: list[Outgoing], live: bool, rep: CycleReport, names: dict) -> None:
        to_send = [o for o in outgoing if o.change.status == ChangeStatus.APPLIED] if live else []
        results: dict[str, tuple[bool, str | None]] = {}
        if to_send:
            try:
                res = await import_prices(self.ozon, [o.update for o in to_send])
                for r in res:
                    err = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in r.errors) or None
                    results[r.offer_id] = (r.updated and not r.errors, err)
            except (OzonError, Exception) as e:  # whole batch failed
                for o in to_send:
                    results[o.offer_id] = (False, f"{type(e).__name__}: {e}"[:300])
        failed: list[str] = []
        with self.db.session() as s:
            for o in outgoing:
                ch = o.change
                ch.cycle_id = rep.cycle_id
                if o in to_send:
                    ok, err = results.get(o.offer_id, (False, "нет ответа Ozon по товару"))
                    if not ok:
                        ch.status, ch.error = ChangeStatus.ERROR, err
                        if o.log:
                            o.log.status = f"{LogStatus.ERROR.value}: {err}"[:200]
                        failed.append(f"{o.offer_id}: {err}")
                        rep.n_errors += 1
                    elif o.log:
                        rep.n_changed += 1
                elif ch.status == ChangeStatus.DRY_RUN:
                    rep.n_changed += 1
                elif ch.status == ChangeStatus.PENDING:
                    rep.n_pending += 1
                s.add(ch)
                if o.approval is not None:
                    s.flush()
                    o.approval.change_id = ch.id
                    s.add(o.approval)
        if failed:
            await self.notifier.send(
                "❌ Ozon не принял цены:\n" + "\n".join("• " + f for f in failed[:20]),
                key="ozon_reject:" + "|".join(sorted(failed))[:120],
                window=timedelta(hours=6),
            )
        for o in outgoing:
            if o.approval is None:
                continue
            ch = o.change
            text = (
                f"❓ {ch.offer_id} {names.get(ch.offer_id, '')[:40]}\n"
                f"{ch.old_price} → {ch.new_price} ₽ (больше порога аномалии)\n"
                f"Маржа после: {ch.margin_pct}%\n{ch.reason[:300]}"
            )
            mid = await self.notifier.send(
                text, buttons=[[("✅ Применить", f"ap:ok:{ch.id}"), ("❌ Отклонить", f"ap:no:{ch.id}")]]
            )
            if mid:
                with self.db.session() as s:
                    a = s.scalar(select(Approval).where(Approval.change_id == ch.id))
                    if a:
                        a.tg_message_id = mid

    # ------------------------------------------------------------------------------------------
    def _floor_for(self, cfg: SheetConfig, oid: str, unit: BuiltInputs | None) -> Decimal | None:
        if unit is None:
            return None
        f = price_for_margin(min_margin_of(cfg.margins.get(oid), cfg.settings), unit.unit)
        return None if f == IMPOSSIBLE else f

    def _manual(
        self, cfg, oid: str, pi: PriceInfo, unit, target: Decimal, now, hourly, source: str, why: str
    ) -> Outgoing | None:
        """Owner-initiated price (rollback / approval): still never below the margin floor or MRC."""
        floor = self._floor_for(cfg, oid, unit)
        row = cfg.strategies.get(oid)
        mrc_floor = guards.mrc_price_floor(
            row.mrc if row else None, pi.price.price, pi.price.marketing_seller_price or pi.price.price
        )
        price, bound = guards.apply_bounds(target, floor, mrc_floor, None, None)
        price = guards.round_rub(price)
        if bound:
            why += f"; поднято до: {bound}"
        if guards.hourly_limit_reached(hourly.get(oid, 0), self.hourly_limit):
            return None
        hourly[oid] = hourly.get(oid, 0) + 1
        upd = PriceUpdate(offer_id=oid, price=price, min_price=min(floor, price) if floor else None)
        ch = PriceChange(
            offer_id=oid,
            ts=now,
            strategy=row.strategy.value if row else "-",
            old_price=pi.price.price,
            new_price=price,
            new_min_price=upd.min_price,
            buyer_price=pi.price.marketing_seller_price,
            margin_pct=(margin(price, unit.unit) * 100).quantize(Decimal("0.01")) if unit else None,
            reason=why,
            status=ChangeStatus.APPLIED,
            source=source,
        )
        entry = LogEntry(
            now,
            oid,
            source,
            pi.price.price,
            price,
            pi.price.marketing_seller_price,
            margin(price, unit.unit) if unit else None,
            why,
            LogStatus.APPLIED.value,
        )
        return Outgoing(oid, upd, ch, entry)

    def _rollback(self, cfg, now, prices, units, hourly, handled, rep) -> list[Outgoing]:
        with self.db.session() as s:
            raw = state.get(s, state.ROLLBACK_REQUEST)
            if raw is None:
                return []
            state.delete(s, state.ROLLBACK_REQUEST)
            try:
                hours = float(raw)
            except ValueError:
                return []
            target_ts = now - timedelta(hours=hours)
            sub = (
                select(PriceSnapshot.offer_id, func.max(PriceSnapshot.ts).label("ts"))
                .where(PriceSnapshot.ts <= target_ts)
                .group_by(PriceSnapshot.offer_id)
                .subquery()
            )
            rows = s.execute(
                select(PriceSnapshot.offer_id, PriceSnapshot.price).join(
                    sub, (PriceSnapshot.offer_id == sub.c.offer_id) & (PriceSnapshot.ts == sub.c.ts)
                )
            ).all()
        out = []
        for oid, old in rows:
            pi = prices.get(oid)
            if pi is None or abs(pi.price.price - old) < 1:
                continue
            o = self._manual(
                cfg,
                oid,
                pi,
                units.get(oid),
                Decimal(old),
                now,
                hourly,
                "rollback",
                f"откат на {hours:g} ч назад к {old}",
            )
            if o:
                out.append(o)
                handled.add(oid)
        rep.message = f"откат на {hours:g} ч: {len(out)} товаров"
        return out

    def _approved(self, cfg, now, prices, units, hourly, handled) -> list[Outgoing]:
        out = []
        with self.db.session() as s:
            rows = s.execute(
                select(Approval, PriceChange)
                .join(PriceChange, PriceChange.id == Approval.change_id)
                .where(PriceChange.status == ChangeStatus.PENDING)
            ).all()
            for a, ch in rows:
                if a.decision is None and now - aware(a.created_at) > APPROVAL_TTL:
                    a.decision, a.decided_at = "expired", utcnow()
                    ch.status, ch.error = ChangeStatus.REJECTED, "не подтверждено за 12 ч"
                elif a.decision == "rejected":
                    ch.status = ChangeStatus.REJECTED
                elif a.decision == "approved":
                    pi = prices.get(ch.offer_id)
                    if pi is None:
                        continue
                    o = self._manual(
                        cfg,
                        ch.offer_id,
                        pi,
                        units.get(ch.offer_id),
                        ch.new_price,
                        now,
                        hourly,
                        "approval",
                        f"подтверждено владельцем: {ch.reason}"[:2000],
                    )
                    if o:
                        o.update.old_price = ch.new_old_price
                        ch.status = ChangeStatus.SKIPPED  # superseded by the applied record
                        out.append(o)
                        handled.add(ch.offer_id)
        return out

    @staticmethod
    def _open_pending(s) -> set[str]:
        return set(s.scalars(select(PriceChange.offer_id).where(PriceChange.status == ChangeStatus.PENDING)))

    @staticmethod
    def _prices_24h_ago(s, now: datetime) -> dict[str, Decimal]:
        lo, hi = now - timedelta(hours=48), now - timedelta(hours=24)
        rows = s.execute(
            select(PriceSnapshot.offer_id, PriceSnapshot.ts, PriceSnapshot.price)
            .where(PriceSnapshot.ts > lo, PriceSnapshot.ts <= hi)
            .order_by(PriceSnapshot.ts)
        ).all()
        return {oid: p for oid, _, p in rows}  # latest wins

    @staticmethod
    def _changes_last_hour(s, now: datetime) -> dict[str, int]:
        rows = s.execute(
            select(PriceChange.offer_id, func.count())
            .where(
                PriceChange.ts > now - timedelta(hours=1),
                PriceChange.status.in_([ChangeStatus.APPLIED, ChangeStatus.DRY_RUN]),
            )
            .group_by(PriceChange.offer_id)
        ).all()
        return {oid: n for oid, n in rows}

    # ------------------------------------------------------------------------------------------
    async def _sync_products(self, by_oid) -> dict[str, str]:
        with self.db.session() as s:
            known = {p.offer_id: p for p in s.scalars(select(Product))}
        missing = [o for o in by_oid if o not in known or not known[o].name]
        info = await product_names(self.ozon, missing) if missing else {}
        with self.db.session() as s:
            for oid, ref in by_oid.items():
                p = s.get(Product, oid)
                if p is None:
                    p = Product(offer_id=oid, product_id=ref.product_id)
                    s.add(p)
                p.product_id, p.sku = ref.product_id, ref.sku or p.sku
                if oid in info:
                    p.name = info[oid]["name"][:512]
                    p.sku = p.sku or info[oid].get("sku")
            return {p.offer_id: p.name for p in s.scalars(select(Product))}

    async def _sales_rows(self, now: datetime) -> list[SalesRow]:
        """Analytics is limited to 1 request/min at Ozon: cache for an hour, keep stale data on errors."""
        with self.db.session() as s:
            cache = state.get_json(s, state.SALES_CACHE, {})
        ts = datetime.fromisoformat(cache["ts"]) if cache.get("ts") else None
        if ts and now - ts < SALES_TTL:
            return [SalesRow(**r) for r in cache.get("rows", [])]
        try:
            d0, d1 = window(now.astimezone(MSK).date(), 30)
            rows = await fetch_sales(self.ozon, d0, d1)
        except Exception as e:
            log.warning("Analytics unavailable, using cache: %s", e)
            return [SalesRow(**r) for r in cache.get("rows", [])]
        with self.db.session() as s:
            state.put_json(
                s,
                state.SALES_CACHE,
                {"ts": now.isoformat(), "rows": [r.model_dump(mode="json") for r in rows]},
            )
        return rows

    @staticmethod
    def _buyouts(rows: list[SalesRow], today: date) -> dict[int, Decimal]:
        agg: dict[int, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * 3)
        for r in rows:
            a = agg[r.sku]
            a[0] += r.ordered_units
            a[1] += r.delivered_units
            a[2] += r.returns
        out = {}
        for sku, (o, dl, rt) in agg.items():
            b = buyout_from_sales(o, dl, rt)
            if b is not None:
                out[sku] = b
        return out

    async def _actions_check(self, cfg, now, by_oid, prices, units, alerts: list[str]) -> None:
        """Hourly: Ozon promotions that would push the buyer price below MRC or the margin floor."""
        with self.db.session() as s:
            last = state.get(s, state.ACTIONS_CHECK_AT)
            if last and now - datetime.fromisoformat(last) < ACTIONS_TTL:
                return
            state.put(s, state.ACTIONS_CHECK_AT, now.isoformat())
        pid_to_oid = {r.product_id: r.offer_id for r in by_oid.values()}
        try:
            acts = [a for a in await ozon_actions.list_actions(self.ozon) if a.is_participating]
            for a in acts:
                for p in await ozon_actions.action_products(self.ozon, a.id):
                    oid = pid_to_oid.get(p.id)
                    if not oid or not p.action_price:
                        continue
                    row, unit = cfg.strategies.get(oid), units.get(oid)
                    msgs = []
                    if row and row.mrc and p.action_price < row.mrc:
                        msgs.append(f"акция «{a.title}»: цена {p.action_price} ниже МРЦ {row.mrc}")
                    if unit:
                        mm = margin(p.action_price, unit.unit)
                        need = min_margin_of(cfg.margins.get(oid), cfg.settings)
                        if mm < need:
                            msgs.append(f"акция «{a.title}»: маржа {mm:.1%} ниже минимума {need:.0%}")
                    alerts += [f"{oid}: {m}" for m in msgs if self._new_alert(oid, m)]
        except Exception as e:
            log.warning("Actions check failed: %s", e)

    def _housekeeping(self, now: datetime) -> None:
        with self.db.session() as s:
            last = state.get(s, "prune_at")
            if last and now - datetime.fromisoformat(last) < timedelta(hours=24):
                return
            state.put(s, "prune_at", now.isoformat())
            s.execute(delete(PriceSnapshot).where(PriceSnapshot.ts < now - SNAPSHOT_KEEP))
        self.notifier.prune()
