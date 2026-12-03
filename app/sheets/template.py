"""Builds the Google Sheet from schema.py.

Usage (on the server / locally, with GOOGLE_SA_JSON and GOOGLE_SHEET_ID set):
    python -m app.sheets.template            # fill the sheet shared with the service account
The service account must have Editor access to the sheet (create an empty sheet yourself and share it:
service accounts often have no Drive quota to own files).
"""

from __future__ import annotations

import logging

from app.engine.economics import TaxMode
from app.sheets.schema import (
    ALL_SHEETS,
    MARGIN,
    SETTINGS,
    SETTINGS_ITEMS,
    STRATEGIES,
    Kind,
    SheetSpec,
    StrategyName,
)

log = logging.getLogger(__name__)
ROWS = 1000
FORMULA_ROWS = 300

# MRC list given by the owner (2026-12-02). Seeded inactive: owner switches on after review.
SEED_MRC = {
    "101264": 1190,
    "723615": 1900,
    "727316": 1990,
    "066773": 1190,
    "067497": 2000,
    "067923": 1500,
    "189897": 2500,
    "313818": 1190,
}


def col_letter(i: int) -> str:
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _c(spec: SheetSpec, key: str, row: int) -> str:
    return f"{col_letter(spec.col_index(key))}{row}"


def _price_formula(row: int, margin_key: str) -> str:
    """Mirror of economics.price_for_margin for margin >= 0. Formulas use en_US syntax (API requirement)."""
    c = lambda k: _c(MARGIN, k, row)  # noqa: E731
    tr = ", ".join(
        f'tax="{t.value}",{v}'
        for t, v in [
            (TaxMode.USN6, "0.06"),
            (TaxMode.USN15, "0"),
            (TaxMode.USN15_VAT5, "5/105"),
            (TaxMode.USN15_VAT7, "7/107"),
            (TaxMode.OSNO_VAT22, "22/122"),
        ]
    )
    return (
        f'=IF({c("offer_id")}="","",IF(OR({c("k_fbo")}="",{c("cost")}=""),"нет данных",'
        f"LET(own,{c('cost')}+{c('packaging')}+{c('inbound')}+{c('other')},tax,{c('tax')},"
        f"trate,IFS({tr},TRUE,0),"
        f'ptax,IFS(tax="{TaxMode.USN6.value}",0,tax="{TaxMode.OSNO_VAT22.value}",0.25,TRUE,0.15),'
        f"mg,{c(margin_key)},acq,{c('rate')},"
        f"dfbo,(1-ptax)*(1-{c('k_fbo')}-acq-trate)-mg,dfbs,(1-ptax)*(1-{c('k_fbs')}-acq-trate)-mg,"
        f"pfbo,IF(dfbo<=0,1E9,(1-ptax)*({c('l_fbo')}+own)/dfbo),"
        f"pfbs,IF(dfbs<=0,1E9,(1-ptax)*({c('l_fbs')}+own)/dfbs),"
        f'res,IFS({c("scheme")}="FBO",pfbo,{c("scheme")}="FBS",pfbs,TRUE,MAX(pfbo,pfbs)),'
        f'IF(res>=1E9,"невозможно",ROUNDUP(res,0)))))'
    )


def _validation(kind: Kind, options: tuple[str, ...]) -> dict | None:
    if kind == Kind.BOOL:
        return {"condition": {"type": "BOOLEAN"}}
    if kind == Kind.ENUM:
        return {
            "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": o} for o in options]},
            "showCustomUi": True,
            "strict": True,
        }
    return None


_FORMATS = {
    Kind.PCT: {"type": "PERCENT", "pattern": "0.0%"},
    Kind.NUM: {"type": "NUMBER", "pattern": "#,##0.##"},
    Kind.FORMULA: {"type": "NUMBER", "pattern": "#,##0"},
    Kind.TIME: {"type": "TIME", "pattern": "hh:mm"},
}


def _rng(sid: int, r0: int, r1: int, c0: int, c1: int) -> dict:
    return {
        "sheetId": sid,
        "startRowIndex": r0,
        "endRowIndex": r1,
        "startColumnIndex": c0,
        "endColumnIndex": c1,
    }


def sheet_requests(spec: SheetSpec, sid: int) -> list[dict]:
    reqs: list[dict] = [
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sid,
                    "gridProperties": {
                        "frozenRowCount": spec.frozen_rows,
                        "rowCount": ROWS,
                        "columnCount": len(spec.cols),
                    },
                    "tabColorStyle": {
                        "rgbColor": dict(zip("red green blue".split(), spec.tab_color, strict=True))
                    },
                },
                "fields": "gridProperties(frozenRowCount,rowCount,columnCount),tabColorStyle",
            }
        },
        {  # header style
            "repeatCell": {
                "range": _rng(sid, 0, 1, 0, len(spec.cols)),
                "cell": {
                    "userEnteredFormat": {
                        "textFormat": {"bold": True},
                        "wrapStrategy": "WRAP",
                        "backgroundColorStyle": {"rgbColor": {"red": 0.93, "green": 0.93, "blue": 0.93}},
                    }
                },
                "fields": "userEnteredFormat(textFormat,wrapStrategy,backgroundColorStyle)",
            }
        },
    ]
    for i, col in enumerate(spec.cols):
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
                    "properties": {"pixelSize": col.width, "hiddenByUser": col.hidden},
                    "fields": "pixelSize,hiddenByUser",
                }
            }
        )
        if spec is SETTINGS:
            continue  # per-row validation below
        v = _validation(col.kind, col.options)
        if v:
            reqs.append({"setDataValidation": {"range": _rng(sid, 1, ROWS, i, i + 1), "rule": v}})
        if col.kind in _FORMATS:
            reqs.append(
                {
                    "repeatCell": {
                        "range": _rng(sid, 1, ROWS, i, i + 1),
                        "cell": {"userEnteredFormat": {"numberFormat": _FORMATS[col.kind]}},
                        "fields": "userEnteredFormat.numberFormat",
                    }
                }
            )
        if col.note:
            reqs.append(
                {
                    "updateCells": {
                        "range": _rng(sid, 0, 1, i, i + 1),
                        "rows": [{"values": [{"note": col.note}]}],
                        "fields": "note",
                    }
                }
            )
    if spec is SETTINGS:
        vi = SETTINGS.col_index("value")
        for r, s in enumerate(SETTINGS_ITEMS, start=1):
            v = _validation(s.kind, s.options)
            if v:
                reqs.append({"setDataValidation": {"range": _rng(sid, r, r + 1, vi, vi + 1), "rule": v}})
            if s.kind in _FORMATS:
                reqs.append(
                    {
                        "repeatCell": {
                            "range": _rng(sid, r, r + 1, vi, vi + 1),
                            "cell": {"userEnteredFormat": {"numberFormat": _FORMATS[s.kind]}},
                            "fields": "userEnteredFormat.numberFormat",
                        }
                    }
                )
    if spec.protected:
        reqs.append(
            {
                "addProtectedRange": {
                    "protectedRange": {
                        "range": {"sheetId": sid},
                        "description": "Пишет только бот",
                        "warningOnly": True,
                    }
                }
            }
        )
    return reqs


def initial_values(spec: SheetSpec) -> list[list]:
    rows: list[list] = [[c.header for c in spec.cols]]
    if spec is MARGIN:
        mi, ti = MARGIN.col_index("min_price"), MARGIN.col_index("target_price")
        for r in range(2, FORMULA_ROWS + 2):
            row = [""] * len(spec.cols)
            row[mi] = _price_formula(r, "min_margin")
            row[ti] = _price_formula(r, "target_margin")
            rows.append(row)
    elif spec is STRATEGIES:
        for oid, mrc in SEED_MRC.items():
            row: list = [""] * len(spec.cols)
            row[spec.col_index("offer_id")] = oid
            row[spec.col_index("active")] = False
            row[spec.col_index("strategy")] = StrategyName.MARGIN.value
            row[spec.col_index("mrc")] = mrc
            row[spec.col_index("comment")] = "МРЦ поставщика — страховка. Проверить и включить"
            rows.append(row)
    elif spec is SETTINGS:
        for s in SETTINGS_ITEMS:
            val: object = s.default
            if s.kind == Kind.BOOL:
                val = s.default == "TRUE"
            elif s.kind in (Kind.NUM, Kind.PCT) and s.default:
                val = float(s.default)
            rows.append([s.key, s.label, val, s.note])
    return rows


def build(spreadsheet) -> str:
    """Create/overwrite all sheets in a gspread Spreadsheet. Returns its URL."""
    existing = {ws.title: ws for ws in spreadsheet.worksheets()}
    for spec in ALL_SHEETS:
        ws = existing.get(spec.title) or spreadsheet.add_worksheet(spec.title, ROWS, len(spec.cols))
        ws.clear()
        spreadsheet.batch_update({"requests": sheet_requests(spec, ws.id)})
        ws.update(initial_values(spec), "A1", value_input_option="USER_ENTERED")
        log.info("Sheet %s ready", spec.title)
    # drop the default empty sheet
    for title, ws in existing.items():
        if title not in {s.title for s in ALL_SHEETS} and title in ("Sheet1", "Лист1"):
            spreadsheet.del_worksheet(ws)
    return spreadsheet.url


def main() -> None:
    import gspread

    from app.config import get_settings
    from app.logging_setup import setup_logging

    s = get_settings()
    setup_logging(s.log_level, s.secret_values())
    gc = gspread.service_account_from_dict(s.google_credentials_info())
    url = build(gc.open_by_key(s.google_sheet_id))
    print(f"Таблица готова: {url}")


if __name__ == "__main__":
    main()
