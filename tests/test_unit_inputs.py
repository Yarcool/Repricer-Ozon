from decimal import Decimal as D

import openpyxl

from app.engine.economics import Scheme, TaxMode, margin, profit
from app.engine.unit_inputs import build_unit, buyout_from_sales
from app.ozon.models import PriceInfo
from app.sheets import template
from app.sheets.backend import MemoryBackend
from app.sheets.import_xlsx import parse_workbook, upsert_margin
from app.sheets.reader import GlobalSettings, MarginRow, read_config
from app.sheets.schema import ALL_SHEETS, MARGIN


def pinfo(price=8750, k_fbo=39, k_fbs=43, trunk=402.8, last_mile=25, fbs_proc=30, fbs_trunk=80):
    return PriceInfo.model_validate({
        "offer_id": "715719", "product_id": 1, "price": {"price": price},
        "commissions": {"sales_percent_fbo": k_fbo, "sales_percent_fbs": k_fbs,
                        "fbo_direct_flow_trans_max_amount": trunk, "fbo_deliv_to_customer_amount": last_mile,
                        "fbs_first_mile_max_amount": fbs_proc, "fbs_direct_flow_trans_max_amount": fbs_trunk,
                        "fbs_deliv_to_customer_amount": last_mile},
    })


def mrow(**kw):
    base = dict(row=1, offer_id="715719", sku=1090943861, name="CKD", cost=D(1220), packaging=D(0),
                inbound=D(0), other=D(0), tax=TaxMode.USN15, scheme=Scheme.FBO, target_margin=None,
                min_margin=None, drr=D(0))
    base.update(kw)
    return MarginRow(**base)


def test_matches_owner_file_715719():
    """Owner's file: FBO profit before ads and tax = 2915.114 at price 8750."""
    b = build_unit(mrow(), pinfo(), GlobalSettings())
    before_tax = (profit(D(8750), b.unit, b.unit.fbo)) / D("0.85")
    assert abs(before_tax - D("2915.114")) < D("0.01")


def test_matches_owner_file_fbs():
    """Owner's file FBS: 2896.65 before ads/tax (returns 12% of FBS logistics 80)."""
    b = build_unit(mrow(scheme=Scheme.FBS), pinfo(), GlobalSettings())
    assert abs(profit(D(8750), b.unit, b.unit.fbs) / D("0.85") - D("2896.65")) < D("0.01")


def test_ads_reduce_margin_and_buyout_priority():
    gs = GlobalSettings()
    no_ads = build_unit(mrow(drr=D(0)), pinfo(), gs)
    ads = build_unit(mrow(drr=D("0.15"), buyout=D("0.75")), pinfo(), gs, buyout_auto=D("0.9"))
    assert ads.buyout == D("0.75") and ads.buyout_source == "sheet" and ads.ad_rate == D("0.2")
    assert margin(D(8750), ads.unit) < margin(D(8750), no_ads.unit)
    auto = build_unit(mrow(drr=None), pinfo(), gs, buyout_auto=D("0.8"))
    assert auto.buyout_source == "ozon" and auto.ad_rate == gs.default_drr / D("0.8")


def test_no_cost_is_none():
    assert build_unit(mrow(cost=None), pinfo(), GlobalSettings()) is None


def test_buyout_from_sales():
    assert buyout_from_sales(D(5), D(5), D(0)) is None
    assert buyout_from_sales(D(100), D(85), D(5)) == D("0.8")


def make_xlsx(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Сводная"
    ws.append(["Товар"])
    ws.append(["Артикул", "SKU", "Название", "Себестоимость", "Цена продажи", "Хранение", "ДРР макс", "% выкупа",
               "Роль", "ABC-анализ"])
    ws.append(["066773", "111", "Крем", 540, 3030, 0, 0.15, None, "маржа", "A"])
    ws.append(["183222", "222", "Сыворотка", 2010, None, None, None, None, None, None])
    ws.append(["183222", "223", None, None, 10000, None, None, None, None, None])
    ws.append(["555555", "333", "Без себестоимости", None, 8000, None, None, None, None, None])
    wb.save(path)


def test_import_and_upsert(tmp_path):
    p = tmp_path / "ue.xlsx"
    make_xlsx(p)
    rep = parse_workbook(str(p))
    assert set(rep.rows) == {"066773", "183222", "555555"}
    assert rep.duplicates == ["183222"] and rep.rows["183222"]["cost"] == 2010.0
    assert any("sku" in c for c in rep.conflicts)
    assert rep.no_cost == ["555555"]
    b = MemoryBackend({s.title: template.initial_values(s) for s in ALL_SHEETS})
    upd, add = upsert_margin(b, rep.rows)
    assert (upd, add) == (0, 3)
    cfg = read_config(b)
    m = cfg.margins["066773"]
    assert m.cost == D(540) and m.drr == D("0.15") and m.role == "маржа" and m.abc == "A"
    assert b.data[MARGIN.title][1][0] == "066773"  # leading zero kept
    upd, add = upsert_margin(b, rep.rows)  # idempotent
    assert (upd, add) == (3, 0)
