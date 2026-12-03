"""Writes back to the sheet: change log, Ozon service columns, new products in «Маржа»."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.config import MSK
from app.sheets.backend import SheetBackend
from app.sheets.reader import p_text
from app.sheets.schema import LOG, MARGIN


@dataclass
class LogEntry:
    ts: datetime
    offer_id: str
    strategy: str
    old_price: Decimal | None
    new_price: Decimal | None
    buyer_price: Decimal | None
    margin: Decimal | None
    reason: str
    status: str

    def row(self) -> list:
        f = lambda d: "" if d is None else float(d)  # noqa: E731
        return [
            self.ts.astimezone(MSK).strftime("%Y-%m-%d %H:%M"),
            self.offer_id,
            self.strategy,
            f(self.old_price),
            f(self.new_price),
            f(self.buyer_price),
            f(self.margin),
            self.reason,
            self.status,
        ]


@dataclass
class ServiceData:
    offer_id: str
    sku: int | None
    name: str
    k_fbo: Decimal
    k_fbs: Decimal
    l_fbo: Decimal
    l_fbs: Decimal
    rate: Decimal
    current_price: Decimal | None = None
    current_margin: Decimal | None = None


def write_log(backend: SheetBackend, entries: list[LogEntry]) -> None:
    if entries:
        backend.append(LOG.title, [e.row() for e in entries])


def write_service(backend: SheetBackend, items: list[ServiceData], now: datetime) -> int:
    """Update hidden Ozon columns by offer_id; append rows for products missing in «Маржа».
    Returns number of appended products."""
    data = backend.read(MARGIN.title)
    header = [p_text(h) for h in (data[0] if data else [])]
    if not header:
        header = [c.header for c in MARGIN.cols]
        backend.update(MARGIN.title, [(0, i, h) for i, h in enumerate(header)])
        data = [header]
    col = {c.key: header.index(c.header) for c in MARGIN.cols if c.header in header}
    oi = col["offer_id"]
    row_of: dict[str, int] = {}
    first_free = len(data)
    for i, r in enumerate(data[1:], start=1):
        oid = p_text(r[oi]) if oi < len(r) else ""
        if oid:
            row_of.setdefault(oid, i)
    # rows that exist only because of pre-filled formulas count as free
    used = [i for i in row_of.values()]
    first_free = (max(used) + 1) if used else 1

    stamp = now.astimezone(MSK).strftime("%Y-%m-%d %H:%M")
    cells: list[tuple[int, int, object]] = []
    added = 0
    for it in items:
        r = row_of.get(it.offer_id)
        if r is None:
            r = first_free
            first_free += 1
            added += 1
            row_of[it.offer_id] = r
            cells += [(r, oi, it.offer_id)]
            if "name" in col:
                cells.append((r, col["name"], it.name))
        vals = {
            "sku": it.sku,
            "k_fbo": it.k_fbo,
            "k_fbs": it.k_fbs,
            "l_fbo": it.l_fbo,
            "l_fbs": it.l_fbs,
            "rate": it.rate,
            "svc_updated": stamp,
            "current_price": it.current_price,
            "current_margin": it.current_margin,
        }
        for k, v in vals.items():
            if k in col and v is not None:
                cells.append((r, col[k], float(v) if isinstance(v, Decimal) else v))
    backend.update(MARGIN.title, cells)
    return added


def _header_map(data: list[list], spec) -> dict[str, int]:
    header = [p_text(h) for h in (data[0] if data else [])]
    return {c.key: header.index(c.header) for c in spec.cols if c.header in header}


def set_product_cells(backend: SheetBackend, spec, offer_id: str, values: dict) -> int:
    """Set cells of the row with this offer_id (creates the row if missing). Returns the 0-based row."""
    data = backend.read(spec.title)
    col = _header_map(data, spec)
    oi = col["offer_id"]
    row = None
    for i, r in enumerate(data[1:], start=1):
        if oi < len(r) and p_text(r[oi]) == offer_id:
            row = i
            break
    if row is None:
        used = [i for i, r in enumerate(data[1:], start=1) if oi < len(r) and p_text(r[oi])]
        row = (max(used) + 1) if used else 1
        values = {"offer_id": offer_id, **values}
    cells = [(row, col[k], float(v) if isinstance(v, Decimal) else v) for k, v in values.items() if k in col]
    backend.update(spec.title, cells)
    return row


def set_setting(backend: SheetBackend, key: str, value) -> bool:
    from app.sheets.schema import SETTINGS

    data = backend.read(SETTINGS.title)
    col = _header_map(data, SETTINGS)
    for i, r in enumerate(data[1:], start=1):
        if col["key"] < len(r) and p_text(r[col["key"]]) == key:
            backend.update(
                SETTINGS.title, [(i, col["value"], float(value) if isinstance(value, Decimal) else value)]
            )
            return True
    return False
