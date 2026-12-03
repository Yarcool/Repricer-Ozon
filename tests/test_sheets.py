from datetime import UTC, datetime, time
from decimal import Decimal as D

from app.engine.economics import Scheme, TaxMode
from app.sheets import template
from app.sheets.backend import MemoryBackend
from app.sheets.reader import p_num, p_pct, p_time, read_config
from app.sheets.schema import ALL_SHEETS, MARGIN, RULES, SETTINGS, STRATEGIES, Kind, Mode, StrategyName
from app.sheets.writer import LogEntry, ServiceData, write_log, write_service


def fresh() -> MemoryBackend:
    return MemoryBackend({s.title: template.initial_values(s) for s in ALL_SHEETS})


def test_template_requests_cover_all_dropdowns_and_checkboxes():
    for spec in ALL_SHEETS:
        reqs = template.sheet_requests(spec, 1)
        vals = [r["setDataValidation"] for r in reqs if "setDataValidation" in r]
        if spec is SETTINGS:
            assert len(vals) == sum(1 for c in __import__("app.sheets.schema", fromlist=["x"]).SETTINGS_ITEMS
                                    if c.kind in (Kind.BOOL, Kind.ENUM))
            continue
        need = [c for c in spec.cols if c.kind in (Kind.BOOL, Kind.ENUM)]
        assert len(vals) == len(need), spec.title
        hidden = [r for r in reqs if r.get("updateDimensionProperties", {}).get("properties", {}).get("hiddenByUser")]
        assert len(hidden) == sum(c.hidden for c in spec.cols)


def test_formula_references_right_columns():
    f = template._price_formula(5, "min_margin")
    assert f.startswith('=IF(A5="","",')
    for key in ("cost", "k_fbo", "k_fbs", "l_fbo", "l_fbs", "rate", "scheme", "tax", "min_margin"):
        assert template._c(MARGIN, key, 5) in f
    for t in TaxMode:
        assert t.value in f
    assert f.count("(") == f.count(")")


def test_col_letter():
    assert [template.col_letter(i) for i in (0, 25, 26, 27, 51, 52)] == ["A", "Z", "AA", "AB", "AZ", "BA"]


def test_parsers():
    assert p_num("1 190,50 ₽") == D("1190.50")
    assert p_num(1190) == D(1190)
    assert p_pct("20%") == D("0.2") and p_pct(0.2) == D("0.2") and p_pct(20) == D("0.2")
    assert p_time(0.5) == time(12, 0) and p_time("09:30") == time(9, 30)


def test_read_defaults_and_seed():
    cfg = read_config(fresh())
    assert cfg.errors == []
    assert cfg.settings.mode == Mode.DRY_RUN and cfg.settings.enabled is True
    assert cfg.settings.max_step == D("0.05") and cfg.settings.default_tax == TaxMode.USN15
    s = cfg.strategies["066773"]  # leading zero kept
    assert s.strategy == StrategyName.MARGIN and s.mrc == D(1190) and s.active is False
    assert len(cfg.strategies) == 8
    assert cfg.margins == {}  # formula-only rows are ignored


def test_read_rows_bad_row_reported_not_fatal():
    b = fresh()
    m = b.data[MARGIN.title]
    m[1][MARGIN.col_index("offer_id")] = "101264"
    m[1][MARGIN.col_index("cost")] = 400
    m[1][MARGIN.col_index("min_margin")] = 0.1
    m[1][MARGIN.col_index("scheme")] = "FBO"
    m[2][MARGIN.col_index("offer_id")] = "723615"
    m[2][MARGIN.col_index("cost")] = "абв"
    b.data[RULES.title].append(["1", "101264", "остаток <", 20, "+%", 10, 1, True])
    b.data[RULES.title].append(["2", "101264", "что-то", 20, "+%", 10, 1, True])
    cfg = read_config(b)
    mr = cfg.margins["101264"]
    assert mr.own_costs == D(400) and mr.scheme == Scheme.FBO and mr.tax == TaxMode.USN15
    assert "723615" not in cfg.margins
    assert len(cfg.rules) == 1 and cfg.rules[0].action_value == D(10)
    assert len(cfg.errors) == 2 and any("строка 3" in e for e in cfg.errors)


def test_header_order_independent():
    b = fresh()
    rows = b.data[STRATEGIES.title]
    b.data[STRATEGIES.title] = [list(reversed(r)) for r in rows]
    cfg = read_config(b)
    assert cfg.strategies["101264"].mrc == D(1190)


def test_settings_override_and_kill_switch():
    b = fresh()
    for r in b.data[SETTINGS.title]:
        if r[0] == "enabled":
            r[2] = False
        if r[0] == "mode":
            r[2] = "боевой"
        if r[0] == "interval_min":
            r[2] = 1
    cfg = read_config(b)
    assert cfg.settings.enabled is False and cfg.settings.mode == Mode.LIVE
    assert cfg.settings.interval_min == 5  # clamp


def test_write_service_fills_existing_and_appends_new():
    b = fresh()
    b.data[MARGIN.title][1][0] = "101264"
    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    sd = lambda oid: ServiceData(oid, 1, f"Товар {oid}", D("0.2"), D("0.22"), D(85), D(140), D("0.015"), D(1190))  # noqa
    added = write_service(b, [sd("101264"), sd("999999")], now)
    m = b.data[MARGIN.title]
    assert added == 1
    assert m[1][MARGIN.col_index("k_fbo")] == 0.2
    assert m[2][0] == "999999" and m[2][MARGIN.col_index("name")] == "Товар 999999"
    assert m[2][MARGIN.col_index("min_price")].startswith('=IF(A3=""')  # formula row reused
    assert m[1][MARGIN.col_index("svc_updated")] == "2026-12-02 13:00"  # MSK


def test_write_log():
    b = fresh()
    write_log(b, [LogEntry(datetime(2026, 12, 2, 6, tzinfo=UTC), "101264", "МРЦ", D(1100), D(1190), D(1190),
                           D("0.21"), "МРЦ", "dry-run")])
    assert b.data["Лог"][-1][:5] == ["2026-12-02 09:00", "101264", "МРЦ", 1100.0, 1190.0]


# --- the sheet formula must agree with the Python engine -------------------------------------
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from app.engine.economics import IMPOSSIBLE, OzonCosts, UnitInputs, price_for_margin  # noqa: E402
from tests.sheet_formula_eval import evaluate  # noqa: E402


@settings(max_examples=300, deadline=None)
@given(
    cost=st.integers(50, 5000), k=st.integers(5, 40), lg=st.integers(0, 400), m=st.integers(0, 40),
    tax=st.sampled_from(list(TaxMode)), scheme=st.sampled_from(list(Scheme)),
)
def test_sheet_formula_matches_engine(cost, k, lg, m, tax, scheme):
    r = 2
    vals = {"offer_id": "x", "cost": cost, "packaging": 10, "inbound": 15, "other": 5, "tax": tax.value,
            "scheme": scheme.value, "min_margin": m / 100, "k_fbo": k / 100, "k_fbs": (k + 2) / 100,
            "l_fbo": lg, "l_fbs": lg + 40, "rate": 0.015}
    cells = {template._c(MARGIN, key, r): v for key, v in vals.items()}
    sheet = evaluate(template._price_formula(r, "min_margin"), cells)
    u = UnitInputs(D(cost + 30), tax, scheme, OzonCosts(D(k) / 100, D(lg)), OzonCosts(D(k + 2) / 100, D(lg + 40)),
                   D("0.015"))
    py = price_for_margin(D(m) / 100, u)
    if py == IMPOSSIBLE:
        assert sheet == "невозможно"
    else:
        assert abs(D(sheet) - py) <= 1, (sheet, py)
