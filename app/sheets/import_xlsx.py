"""Import the owner's unit-economics workbook (sheet «Сводная», headers in row 2) into «Маржа».

    python -m app.sheets.import_xlsx path/to/file.xlsx            # report only
    python -m app.sheets.import_xlsx path/to/file.xlsx --write    # write to the Google Sheet

Only inputs are imported (cost, storage, DRR, buyout, role, ABC). Ozon tariffs come from the API,
percent costs (packaging 2%, losses 5%, returns 12%, acquiring 1.3%) live in «Настройки».
Duplicate article rows are merged: the first non-empty value of each field wins.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import Any

from app.sheets.backend import SheetBackend
from app.sheets.reader import p_num, p_pct, p_text
from app.sheets.schema import MARGIN

# file header -> our key
HEADERS = {
    "Артикул": "offer_id",
    "SKU": "sku",
    "Название": "name",
    "Себестоимость": "cost",
    "Хранение": "storage",
    "ДРР макс": "drr",
    "% выкупа": "buyout",
    "Роль": "role",
    "ABC-анализ": "abc",
    "Цена продажи": "file_price",
}
IMPORT_KEYS = ("sku", "name", "cost", "storage", "drr", "buyout", "role", "abc")


@dataclass
class ImportReport:
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    no_cost: list[str] = field(default_factory=list)
    no_drr: list[str] = field(default_factory=list)

    def text(self) -> str:
        lines = [f"Товаров: {len(self.rows)}"]
        if self.duplicates:
            lines.append(f"Повторы артикулов (склеены): {', '.join(self.duplicates)}")
        lines += [f"  конфликт: {c}" for c in self.conflicts]
        if self.no_cost:
            lines.append(f"Нет себестоимости ({len(self.no_cost)}): {', '.join(self.no_cost)}")
        if self.no_drr:
            lines.append(f"Нет ДРР ({len(self.no_drr)}), возьмётся ДРР по умолчанию")
        return "\n".join(lines)


def _clean(key: str, v: Any) -> Any:
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    if key in ("cost", "storage", "file_price"):
        n = p_num(v)
        return None if n is None else float(n)
    if key in ("drr", "buyout"):
        n = p_pct(v)
        return None if n is None else float(n)
    if key == "sku":
        return p_text(v)
    return p_text(v)


def parse_workbook(path: str) -> ImportReport:
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb["Сводная"]
    rows = list(ws.iter_rows(values_only=True))
    header = [p_text(h) for h in rows[1]]
    pos = {key: header.index(h) for h, key in HEADERS.items() if h in header}
    if "offer_id" not in pos:
        raise ValueError("В листе «Сводная» нет колонки «Артикул» во 2-й строке")
    rep = ImportReport()
    for raw in rows[2:]:
        rec = {k: _clean(k, raw[i] if i < len(raw) else None) for k, i in pos.items()}
        oid = rec.get("offer_id")
        if not oid:
            continue
        if oid in rep.rows:
            cur = rep.rows[oid]
            if oid not in rep.duplicates:
                rep.duplicates.append(oid)
            for k, v in rec.items():
                if v is None:
                    continue
                if cur.get(k) is None:
                    cur[k] = v
                elif cur[k] != v:
                    rep.conflicts.append(f"{oid}: «{k}» {cur[k]} vs {v}, оставлено {cur[k]}")
        else:
            rep.rows[oid] = rec
    rep.no_cost = [o for o, r in rep.rows.items() if r.get("cost") is None]
    rep.no_drr = [o for o, r in rep.rows.items() if r.get("drr") is None]
    return rep


def upsert_margin(backend: SheetBackend, rows: dict[str, dict[str, Any]]) -> tuple[int, int]:
    """Write imported inputs into «Маржа» by offer_id. Returns (updated, added).
    Existing non-empty cells are overwritten only for imported fields."""
    data = backend.read(MARGIN.title)
    header = [p_text(h) for h in data[0]]
    col = {c.key: header.index(c.header) for c in MARGIN.cols if c.header in header}
    oi = col["offer_id"]
    row_of = {}
    for i, r in enumerate(data[1:], start=1):
        o = p_text(r[oi]) if oi < len(r) else ""
        if o:
            row_of.setdefault(o, i)
    nxt = (max(row_of.values()) + 1) if row_of else 1
    cells: list[tuple[int, int, Any]] = []
    upd = add = 0
    for oid, rec in rows.items():
        r = row_of.get(oid)
        if r is None:
            r, nxt, add = nxt, nxt + 1, add + 1
            cells.append((r, oi, oid))
        else:
            upd += 1
        for k in IMPORT_KEYS:
            if k in col and rec.get(k) is not None:
                cells.append((r, col[k], rec[k]))
    backend.update(MARGIN.title, cells)
    return upd, add


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    rep = parse_workbook(a.path)
    print(rep.text())
    if a.write:
        import gspread

        from app.config import get_settings
        from app.sheets.backend import GspreadBackend

        s = get_settings()
        gc = gspread.service_account_from_dict(s.google_credentials_info())
        upd, add = upsert_margin(GspreadBackend(gc.open_by_key(s.google_sheet_id)), rep.rows)
        print(f"Записано в «Маржа»: обновлено {upd}, добавлено {add}")


if __name__ == "__main__":
    main()
