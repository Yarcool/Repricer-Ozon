from decimal import Decimal as D

from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.economics import (
    IMPOSSIBLE,
    OzonCosts,
    Scheme,
    TaxMode,
    UnitInputs,
    margin,
    price_for_margin,
    profit,
)


def unit(tax=TaxMode.USN15, scheme=Scheme.BOTH, own="500", k_fbo="0.2", k_fbs="0.22", l_fbo="85", l_fbs="140", acq="0.015"):
    return UnitInputs(D(own), tax, scheme, OzonCosts(D(k_fbo), D(l_fbo)), OzonCosts(D(k_fbs), D(l_fbs)), D(acq))


def test_usn15_hand_calc():
    u = unit(scheme=Scheme.FBO)
    # p=1190: payout = 1190*(1-0.2-0.015) - 85 = 849.15; base = 349.15; profit = 0.85*349.15
    assert profit(D(1190), u, u.fbo) == D("296.7775")
    assert round(margin(D(1190), u), 4) == round(D("296.7775") / 1190, 4)


def test_usn6_revenue_tax():
    u = unit(tax=TaxMode.USN6, scheme=Scheme.FBO)
    assert profit(D(1000), u, u.fbo) == D(1000) * (1 - D("0.2") - D("0.015") - D("0.06")) - 85 - 500


def test_both_takes_worst_scheme():
    u = unit()
    assert price_for_margin(D("0.1"), u) == max(
        price_for_margin(D("0.1"), unit(scheme=Scheme.FBO)), price_for_margin(D("0.1"), unit(scheme=Scheme.FBS))
    )


def test_impossible():
    assert price_for_margin(D("0.9"), unit()) == IMPOSSIBLE


def test_loss_untaxed():
    u = unit(scheme=Scheme.FBO)
    assert profit(D(100), u, u.fbo) < 0
    assert profit(D(100), u, u.fbo) == D(100) * (1 - D("0.2") - D("0.015")) - 85 - 500


@settings(max_examples=400)
@given(
    own=st.decimals(10, 20000, places=2),
    k=st.decimals("0.05", "0.45", places=3),
    lg=st.decimals(0, 800, places=2),
    m=st.decimals("-0.2", "0.4", places=3),
    tax=st.sampled_from(list(TaxMode)),
    scheme=st.sampled_from(list(Scheme)),
)
def test_price_for_margin_is_minimal_and_sufficient(own, k, lg, m, tax, scheme):
    u = UnitInputs(own, tax, scheme, OzonCosts(k, lg), OzonCosts(k + D("0.02"), lg + 40), D("0.015"))
    p = price_for_margin(m, u)
    if p == IMPOSSIBLE:
        return
    assert margin(p, u) >= m - D("1e-9")
    if p > 1:
        assert margin(p - 1, u) < m + D("1e-9")
