from datetime import time
from decimal import Decimal as D

from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.calculator import History, Status, decide
from app.engine.economics import margin, price_for_margin
from app.sheets.reader import CompetitorRow, CrossRow, GlobalSettings, RuleRow, ScheduleRow
from app.sheets.schema import CompetitorMode, CrossSource, RuleAction, RuleCondition, StepUnit, StrategyName
from app.strategies.schedule import STATE_BASE
from tests.factories import NOW, ctx, margin_row, price_info


def floor_of(c):
    return price_for_margin(GlobalSettings().default_min_margin, c.unit.unit)


# ---------------- Маржинальность / пол -------------------------------------------------------
def test_margin_keeps_price_when_above_floor():
    d = decide(ctx(), History())
    assert d.status == Status.SKIP and d.new_price is None
    assert d.min_price == d.margin_floor and d.margin_floor < 3000


def immediate():
    return GlobalSettings(floor_raise_mode="сразу")


def test_price_below_floor_is_raised_even_past_step():
    c = ctx(pi=price_info(price=1200), settings=immediate())
    f = floor_of(c)
    d = decide(c, History())
    assert d.new_price == f and d.new_price > 1200 * D("1.05")  # floor beats the 5% step
    assert margin(d.new_price, c.unit.unit) >= D("0.08") - D("1e-9")


def test_target_margin_moves_with_step_limit():
    c = ctx(mr=margin_row(target=D("0.30")))
    d = decide(c, History())
    assert d.new_price == 3150  # +5% max per cycle
    assert d.status == Status.CHANGE


def test_no_cost_blocks():
    d = decide(ctx(mr=margin_row(cost=None)), History())
    assert d.status == Status.BLOCKED and "себестоимости" in d.reason


def test_realistic_owner_case_near_floor():
    """066773 from the owner's file: price 3030, cost 540, 39% commission, DRR 15% → close to the 8% floor."""
    c = ctx(pi=price_info(price=3030, trunk=206.8), mr=margin_row(drr=D("0.15")))
    d = decide(c, History())
    assert D("0.08") <= d.margin_now < D("0.11") and d.status == Status.SKIP


def test_impossible_floor_blocks():
    d = decide(ctx(pi=price_info(k=90)), History())
    assert d.status == Status.BLOCKED


# ---------------- МРЦ --------------------------------------------------------------------------
def test_mrc_is_hard_floor_for_any_strategy_and_disables_auto_actions():
    c = ctx(pi=price_info(price=3000, auto_action=True), mrc=D(3500), strategy=StrategyName.MARGIN)
    d = decide(c, History())
    assert d.new_price == 3500 and "МРЦ" in d.reason
    assert d.auto_action == "DISABLED" and d.min_price >= 3500


def test_mrc_strategy_raises_when_seller_promo_breaks_it():
    c = ctx(pi=price_info(price=3000, msp=2700), mrc=D(2900), strategy=StrategyName.MRC, max_step=D("0.5"))
    d = decide(c, History())
    assert d.new_price == 3200  # buyer price 2700 -> 2900, discount 300 kept


def test_mrc_strategy_never_lowers():
    d = decide(ctx(mrc=D(1190), strategy=StrategyName.MRC), History())
    assert d.new_price is None


# ---------------- Кросс-цена -------------------------------------------------------------------
def test_cross_manual_reference_with_tolerance():
    c = ctx(strategy=StrategyName.CROSS, cross_group="g1", max_step=D("0.5"))
    c.cross = [CrossRow("g1", "", D(2800), CrossSource.MANUAL, D("0.02"), True)]
    assert decide(c, History()).new_price == 2800
    c.cross = [CrossRow("g1", "", D(2980), CrossSource.MANUAL, D("0.02"), True)]
    assert decide(c, History()).new_price is None  # within tolerance


def test_cross_from_price_index():
    c = ctx(strategy=StrategyName.CROSS, pi=price_info(self_mp=3100))
    c.cross = [CrossRow("g", "066773", None, CrossSource.PRICE_INDEX, D(0), True)]
    assert decide(c, History()).new_price == 3100


def test_cross_no_reference_alerts():
    d = decide(ctx(strategy=StrategyName.CROSS), History())
    assert d.new_price is None and d.alerts


# ---------------- Правила ----------------------------------------------------------------------
def rule(cond, val, act, av, prio=1, target="066773"):
    return RuleRow("1", target, cond, str(val), act, D(av), prio, True)


def test_rules_stock_low_raises_and_floor_holds():
    c = ctx(strategy=StrategyName.RULES, stock=10, max_step=D("0.2"))
    c.rules = [rule(RuleCondition.STOCK_LT, 20, RuleAction.PLUS_PCT, 10)]
    assert decide(c, History()).new_price == 3300
    c2 = ctx(strategy=StrategyName.RULES, sales=(0, 0, 0), max_step=D("0.9"))
    c2.rules = [rule(RuleCondition.SALES7_LT, 1, RuleAction.MINUS_PCT, 80)]
    d = decide(c2, History())
    assert d.new_price == floor_of(c2) and d.floor_hit  # never below the margin floor


def test_rules_priority_order_and_weekday():
    c = ctx(strategy=StrategyName.RULES, max_step=D("0.5"))
    c.rules = [rule(RuleCondition.WEEKDAY, "чт", RuleAction.SET, 3400, 1),
               rule(RuleCondition.WEEKDAY, "чт,пт", RuleAction.PLUS_RUB, 100, 2)]
    assert decide(c, History()).new_price == 3500


def test_rules_on_top_of_margin():
    c = ctx(rules_on_top=True, stock=5)
    c.rules = [rule(RuleCondition.STOCK_LT, 20, RuleAction.PLUS_PCT, 3)]
    assert decide(c, History()).new_price == 3090


def test_rule_without_data_is_skipped():
    c = ctx(strategy=StrategyName.RULES, stock=None)
    c.rules = [rule(RuleCondition.STOCK_LT, 20, RuleAction.PLUS_PCT, 10)]
    d = decide(c, History())
    assert d.new_price is None and d.alerts


# ---------------- Карта цен --------------------------------------------------------------------
def test_schedule_main_and_return_to_base():
    c = ctx(strategy=StrategyName.SCHEDULE)
    c.schedule = [ScheduleRow("066773", "чт", time(10), time(14), "-10%", True)]
    d = decide(c, History())
    assert d.new_price == 2700 and c.state[STATE_BASE] == "3000"  # planned: skips 5% step
    c.price = price_info(price=2700)
    c.now = NOW.replace(hour=15)
    d2 = decide(c, History())
    assert d2.new_price == 3000 and STATE_BASE not in c.state


def test_schedule_overnight_window():
    c = ctx(strategy=StrategyName.SCHEDULE, now=NOW.replace(hour=2))  # Thu 02:00 belongs to Wed 22:00–06:00
    c.schedule = [ScheduleRow("066773", "ср", time(22), time(6), "2900", True)]
    assert decide(c, History()).new_price == 2900


def test_schedule_date_and_inactive():
    c = ctx(schedule_on_top=True)
    c.schedule = [ScheduleRow("066773", "03.12.2026", None, None, "+2%", True)]
    assert decide(c, History()).new_price == 3060
    c.schedule = [ScheduleRow("066773", "03.12.2026", None, None, "+2%", False)]
    assert decide(c, History()).new_price is None


# ---------------- Конкуренты -------------------------------------------------------------------
def test_competitors_below_min():
    c = ctx(strategy=StrategyName.COMPETITORS, pi=price_info(competitor=2950))
    c.competitor = CompetitorRow("066773", CompetitorMode.BELOW, D(10), StepUnit.RUB, True)
    assert decide(c, History()).new_price == 2940


def test_competitors_no_data_no_change():
    c = ctx(strategy=StrategyName.COMPETITORS)
    c.competitor = CompetitorRow("066773", CompetitorMode.EQUAL, D(0), StepUnit.RUB, True)
    d = decide(c, History())
    assert d.new_price is None and any("нет данных" in a for a in d.alerts)


# ---------------- предохранители ---------------------------------------------------------------
def test_min_delta_skip():
    c = ctx(mr=margin_row(target=D("0.30")), max_step=D("0.0003"))
    assert decide(c, History()).status == Status.SKIP


def test_hourly_limit_blocks():
    c = ctx(mr=margin_row(target=D("0.30")))
    d = decide(c, History(changes_last_hour=10))
    assert d.status == Status.BLOCKED and "10 изменений" in d.reason


def test_daily_limit():
    c = ctx(mr=margin_row(target=D("0.30")), max_step=D("0.5"))
    d = decide(c, History(price_24h_ago=D(2800)))
    assert d.new_price == 3220  # 2800 * 1.15


def test_anomaly_needs_approval():
    c = ctx(pi=price_info(price=1200), settings=immediate())  # floor jump is large
    d = decide(c, History(yesterday_price=D(1200)))
    assert d.status == Status.PENDING and d.new_price == floor_of(c)


def test_old_price_rules():
    c = ctx(mr=margin_row(target=D("0.30")), old_price_pct=D("0.2"))
    d = decide(c, History())
    assert d.old_price == 3780
    c2 = ctx(mr=margin_row(target=D("0.30")), pi=price_info(old=3200))
    d2 = decide(c2, History())
    assert d2.old_price == 0 and "сброшена" in d2.reason  # 3200 too close to 3150


def test_ceiling_and_manual_floor():
    c = ctx(mr=margin_row(target=D("0.30")), ceiling=D(3050))
    assert decide(c, History()).new_price == 3050
    c2 = ctx(floor=D(3100), max_step=D("0.5"))
    assert decide(c2, History()).new_price == 3100


def test_ceiling_below_margin_floor_floor_wins():
    c = ctx(pi=price_info(price=1200), ceiling=D(1000), settings=immediate())
    assert decide(c, History()).new_price == floor_of(c)


@settings(max_examples=300, deadline=None)
@given(
    price=st.integers(300, 20000), cost=st.integers(50, 4000), k=st.integers(10, 45), trunk=st.integers(0, 600),
    target=st.one_of(st.none(), st.integers(0, 60)), step=st.integers(1, 90),
    ceiling=st.one_of(st.none(), st.integers(100, 30000)), manual=st.one_of(st.none(), st.integers(100, 30000)),
    strat=st.sampled_from([StrategyName.MARGIN, StrategyName.RULES, StrategyName.MRC]),
    rule_pct=st.integers(-90, 90),
)
def test_never_below_margin_floor(price, cost, k, trunk, target, step, ceiling, manual, strat, rule_pct):
    c = ctx(strategy=strat, pi=price_info(price=price, k=k, trunk=trunk),
            mr=margin_row(cost=cost, target=None if target is None else D(target) / 100),
            max_step=D(step) / 100, ceiling=D(ceiling) if ceiling else None, floor=D(manual) if manual else None,
            mrc=D(500))
    act = RuleAction.PLUS_PCT if rule_pct >= 0 else RuleAction.MINUS_PCT
    c.rules = [rule(RuleCondition.STOCK_GT, 0, act, abs(rule_pct))]
    d = decide(c, History())
    if d.status == Status.BLOCKED and d.new_price is None:
        return
    final = d.new_price or d.current
    if d.new_price is not None:
        # never below the floor; a product already below it is never pushed further down
        assert d.new_price >= min(d.margin_floor, D(price))
        if d.new_price >= d.margin_floor:
            assert margin(d.new_price, c.unit.unit) >= D("0.08") - D("1e-9")
        if d.margin_floor <= price:  # step limit holds unless the floor forced a raise
            mrc_floor = 500
            assert abs(d.new_price - price) <= price * D(step) / 100 + 1 or d.new_price in (
                d.margin_floor, ceiling, manual, mrc_floor)
    assert final > 0


# ---------------- owner's rule: gradual raise to the floor, not for products without ads ------
def test_gradual_raise_one_percent_per_day_with_ads():
    c = ctx(pi=price_info(price=1200), mr=margin_row(drr=D("0.15")))
    d = decide(c, History())
    assert d.new_price == 1212 and d.min_price == 1212  # +1%, min_price never above the price
    c.price = price_info(price=1212)
    c.now = NOW.replace(hour=20)
    assert decide(c, History()).new_price is None  # not again within 24h
    c.now = NOW.replace(day=4, hour=13)
    assert decide(c, History()).new_price == 1224


def test_no_raise_without_ads_and_never_lower():
    for drr in (None, D("0.03")):
        c = ctx(pi=price_info(price=1200), mr=margin_row(drr=drr))
        d = decide(c, History())
        assert d.new_price is None and any("без рекламы" in a for a in d.alerts)
    c = ctx(strategy=StrategyName.RULES, pi=price_info(price=1200), mr=margin_row(drr=None), max_step=D("0.5"))
    c.rules = [rule(RuleCondition.STOCK_GT, 0, RuleAction.MINUS_PCT, 20)]
    assert decide(c, History()).new_price is None  # below floor: no further decrease
