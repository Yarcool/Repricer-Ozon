"""Everything the bot reads or changes, through the DB only. The bot never talks to Ozon:
the worker is the single writer of prices (it picks up the bot's requests within seconds)."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select

from app import state
from app.db.models import Approval, ChangeStatus, PriceChange, PriceSnapshot, Product, utcnow
from app.db.session import Database
from app.engine.cycle import aware


@dataclass
class ProductCard:
    offer_id: str
    name: str
    sku: int | None
    info: dict
    price: str | None
    changes: list[PriceChange]


class BotService:
    def __init__(self, db: Database):
        self.db = db

    # --- state ---------------------------------------------------------------------------------
    def status(self) -> dict:
        with self.db.session() as s:
            last = state.get_json(s, state.LAST_CYCLE, {}) or {}
            return {
                "last": last,
                "stopped": state.get(s, state.STOPPED) == "1",
                "override": state.get(s, state.MODE_OVERRIDE),
                "pending": s.scalar(
                    select(func.count())
                    .select_from(PriceChange)
                    .where(PriceChange.status == ChangeStatus.PENDING)
                ),
                "changes_24h": s.scalar(
                    select(func.count())
                    .select_from(PriceChange)
                    .where(
                        PriceChange.ts > utcnow() - timedelta(hours=24),
                        PriceChange.status.in_([ChangeStatus.APPLIED, ChangeStatus.DRY_RUN]),
                    )
                ),
            }

    def set_stopped(self, stopped: bool) -> None:
        with self.db.session() as s:
            if stopped:
                state.put(s, state.STOPPED, "1")
            else:
                state.delete(s, state.STOPPED)
                state.put(s, state.RUN_NOW, "1")

    def set_mode(self, mode: str | None) -> None:
        """'dry' | 'live' | None (= as in the sheet)."""
        with self.db.session() as s:
            if mode:
                state.put(s, state.MODE_OVERRIDE, mode)
            else:
                state.delete(s, state.MODE_OVERRIDE)
            state.put(s, state.RUN_NOW, "1")

    def run_now(self) -> None:
        with self.db.session() as s:
            state.put(s, state.RUN_NOW, "1")

    def request_rollback(self, hours: float) -> None:
        with self.db.session() as s:
            state.put(s, state.ROLLBACK_REQUEST, str(hours))

    def decide_approval(self, change_id: int, ok: bool) -> PriceChange | None:
        """Returns the change if it was still waiting; None if already decided/expired."""
        with self.db.session() as s:
            a = s.scalar(select(Approval).where(Approval.change_id == change_id))
            ch = s.get(PriceChange, change_id)
            if a is None or ch is None or a.decision is not None or ch.status != ChangeStatus.PENDING:
                return None
            a.decision, a.decided_at = ("approved" if ok else "rejected"), utcnow()
            if not ok:
                ch.status = ChangeStatus.REJECTED
            else:
                state.put(s, state.RUN_NOW, "1")
            return ch

    # --- products ------------------------------------------------------------------------------
    def find(self, query: str) -> list[Product]:
        q = query.strip()
        with self.db.session() as s:
            exact = s.get(Product, q)
            if exact:
                return [exact]
            ql = q.lower()  # in Python: SQLite lower() ignores Cyrillic
            prods = s.scalars(select(Product).order_by(Product.offer_id)).all()
            return [p for p in prods if ql in p.name.lower() or ql in p.offer_id.lower()][:8]

    def card(self, offer_id: str, n_changes: int = 5) -> ProductCard | None:
        with self.db.session() as s:
            p = s.get(Product, offer_id)
            if p is None:
                return None
            info = state.product_states(s).get(offer_id, {}).get("info")
            snap = s.scalar(
                select(PriceSnapshot.price)
                .where(PriceSnapshot.offer_id == offer_id)
                .order_by(PriceSnapshot.ts.desc())
                .limit(1)
            )
            changes = list(
                s.scalars(
                    select(PriceChange)
                    .where(PriceChange.offer_id == offer_id)
                    .order_by(PriceChange.ts.desc())
                    .limit(n_changes)
                )
            )
            return ProductCard(
                p.offer_id,
                p.name,
                p.sku,
                json.loads(info) if info else {},
                str(snap) if snap else None,
                changes,
            )

    # --- reports -------------------------------------------------------------------------------
    def changes_since(self, hours: int = 24) -> list[PriceChange]:
        with self.db.session() as s:
            return list(
                s.scalars(
                    select(PriceChange)
                    .where(PriceChange.ts > utcnow() - timedelta(hours=hours))
                    .order_by(PriceChange.ts)
                )
            )

    def names(self) -> dict[str, str]:
        with self.db.session() as s:
            return {p.offer_id: p.name for p in s.scalars(select(Product))}

    def below_floor(self) -> list[tuple[str, dict]]:
        with self.db.session() as s:
            out = []
            for oid, st in state.product_states(s).items():
                info = json.loads(st["info"]) if st.get("info") else {}
                if any("пол" in a for a in info.get("alerts", [])):
                    out.append((oid, info))
            return out

    def xlsx(self, hours: int = 24) -> bytes:
        from openpyxl import Workbook

        names = self.names()
        wb = Workbook()
        ws = wb.active
        ws.title = "Изменения"
        ws.append(["Время (UTC)", "offer_id", "Название", "Стратегия", "Было", "Стало", "Маржа, %",
                   "Статус", "Источник", "Причина", "Ошибка"])  # fmt: skip
        for c in self.changes_since(hours):
            ws.append([
                aware(c.ts).strftime("%Y-%m-%d %H:%M"), c.offer_id, names.get(c.offer_id, ""), c.strategy,
                float(c.old_price), float(c.new_price),
                float(c.margin_pct) if c.margin_pct is not None else None,
                c.status.value, c.source, c.reason, c.error,
            ])  # fmt: skip
        for col, w in zip("ABCDEFGHIJK", (17, 12, 40, 16, 10, 10, 10, 12, 10, 80, 40), strict=True):
            ws.column_dimensions[col].width = w
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
