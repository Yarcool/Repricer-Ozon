"""End-to-end cycle: fake Ozon + in-memory sheet + SQLite."""

from datetime import timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app import state
from app.db.models import Approval, Base, ChangeStatus, Cycle, PriceChange, PriceSnapshot
from app.db.session import Database
from app.engine.cycle import Engine, rules_for
from app.notify import Notifier
from app.ozon.client import OzonClient
from app.sheets import template
from app.sheets.backend import MemoryBackend
from app.sheets.reader import RuleRow
from app.sheets.schema import ALL_SHEETS, LOG, MARGIN, SETTINGS, STRATEGIES, RuleAction, RuleCondition
from tests.factories import NOW
from tests.mock_ozon import FakeOzon


def set_row(b: MemoryBackend, spec, values: dict) -> None:
    sheet = b.data[spec.title]
    header = sheet[0]
    oid_col = header.index("offer_id") if "offer_id" in header else None
    row = None
    if oid_col is not None:
        for r in sheet[1:]:
            if len(r) > oid_col and r[oid_col] == values.get("offer_id"):
                row = r
        if row is None:
            for r in sheet[1:]:
                if len(r) <= oid_col or r[oid_col] in ("", None):
                    row = r
                    break
    if row is None:
        row = [""] * len(header)
        sheet.append(row)
    while len(row) < len(header):
        row.append("")
    for k, v in values.items():
        row[spec.col_index(k)] = v


def set_setting(b: MemoryBackend, key: str, value) -> None:
    for r in b.data[SETTINGS.title][1:]:
        if r[0] == key:
            r[2] = value
            return
    raise KeyError(key)


class Env:
    def __init__(self, tmp_path):
        self.fake = FakeOzon()
        self.sheet = MemoryBackend({s.title: template.initial_values(s) for s in ALL_SHEETS})
        self.db = Database(f"sqlite:///{tmp_path / 't.db'}")
        Base.metadata.create_all(self.db.engine)
        self.ozon = OzonClient("1", "k", transport=self.fake.transport(), backoff_base=0)
        self.notifier = Notifier(self.db, "", [])
        self.now = NOW
        self.engine = Engine(self.db, self.ozon, self.sheet, self.notifier, clock=lambda: self.now)

    def product(self, oid="066773", price=3000.0, cost=540, strategy="Маржинальность", target=0.30, **kw):
        pid = 100 + len(self.fake.products)
        self.fake.add(oid, pid, price, **kw)
        set_row(self.sheet, MARGIN, {"offer_id": oid, "cost": cost, "target_margin": target, "drr": 0.1})
        set_row(self.sheet, STRATEGIES, {"offer_id": oid, "active": True, "strategy": strategy, "mrc": ""})

    def changes(self):
        with self.db.session() as s:
            return list(s.scalars(select(PriceChange).order_by(PriceChange.id)))

    def log_rows(self):
        return self.sheet.data[LOG.title][1:]


@pytest.fixture
async def env(tmp_path):
    e = Env(tmp_path)
    yield e
    await e.ozon.aclose()


async def test_dry_run_records_but_sends_nothing(env):
    env.product()
    rep = await env.engine.run_cycle()
    assert rep.status == "ok" and rep.mode == "dry_run"
    assert rep.n_changed == 1
    assert env.fake.imports == []
    ch = env.changes()
    assert len(ch) == 1 and ch[0].status == ChangeStatus.DRY_RUN
    assert ch[0].new_price == D(2850)  # max step 5% toward the 30% target
    assert len(env.log_rows()) == 1
    # same decision next cycle: no new sheet log line (no spam every 10 minutes)
    env.now += timedelta(minutes=10)
    await env.engine.run_cycle()
    assert len(env.log_rows()) == 1
    # service columns were written back
    m = env.sheet.data[MARGIN.title]
    assert m[1][MARGIN.col_index("current_price")] == 3000.0


async def test_live_sends_and_updates(env):
    env.product()
    set_setting(env.sheet, "mode", "боевой")
    rep = await env.engine.run_cycle()
    assert rep.mode == "live" and rep.n_changed == 1
    assert len(env.fake.imports) == 1
    sent = env.fake.imports[0]
    assert sent["price"] == "2850.00" and D(sent["min_price"]) <= D(2850)
    assert env.fake.products["066773"]["price"]["price"] == 2850
    assert env.changes()[0].status == ChangeStatus.APPLIED


async def test_bot_override_wins_over_sheet(env):
    env.product()
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        state.put(s, state.MODE_OVERRIDE, "dry")
    rep = await env.engine.run_cycle()
    assert rep.mode == "dry_run" and env.fake.imports == []


async def test_kill_switch_stops_everything(env):
    env.product()
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        state.put(s, state.STOPPED, "1")
    rep = await env.engine.run_cycle()
    assert rep.status == "stopped"
    assert env.fake.calls == []
    set_setting(env.sheet, "enabled", False)
    with env.db.session() as s:
        state.delete(s, state.STOPPED)
    assert (await env.engine.run_cycle()).status == "stopped"


async def test_no_cost_is_blocked_and_alerted_once(env):
    env.product(cost="")
    set_setting(env.sheet, "mode", "боевой")
    await env.engine.run_cycle()
    assert env.fake.imports == []
    assert any("нет себестоимости" in t for t in env.notifier.sent)
    n = len(env.notifier.sent)
    env.now += timedelta(minutes=10)
    await env.engine.run_cycle()
    assert len(env.notifier.sent) == n  # no repeat within 24h


async def test_ozon_rejection_is_error_and_notified(env):
    env.product()
    env.fake.reject_offers["066773"] = "PRICE_TOO_LOW"
    set_setting(env.sheet, "mode", "боевой")
    rep = await env.engine.run_cycle()
    assert rep.n_errors == 1
    assert env.changes()[0].status == ChangeStatus.ERROR
    assert any("Ozon не принял" in t for t in env.notifier.sent)


async def test_hourly_limit(env):
    env.product()
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        for i in range(10):
            s.add(
                PriceChange(
                    offer_id="066773",
                    ts=env.now - timedelta(minutes=5 + i),
                    strategy="x",
                    old_price=D(3000),
                    new_price=D(3000),
                    status=ChangeStatus.APPLIED,
                )
            )
    await env.engine.run_cycle()
    assert env.fake.imports == []


async def test_approved_anomaly_is_applied_next_cycle(env):
    env.product(target="")  # strategy alone would not move the price
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        ch = PriceChange(
            offer_id="066773",
            ts=env.now,
            strategy="Маржинальность",
            old_price=D(3000),
            new_price=D(3500),
            status=ChangeStatus.PENDING,
            reason="тест",
        )
        s.add(ch)
        s.flush()
        s.add(Approval(change_id=ch.id, decision="approved"))
    await env.engine.run_cycle()
    assert [p["price"] for p in env.fake.imports] == ["3500.00"]
    statuses = [(c.source, c.status) for c in env.changes()]
    assert ("approval", ChangeStatus.APPLIED) in statuses


async def test_rollback_restores_old_price_but_respects_floor(env):
    env.product(target="")
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        s.add(PriceSnapshot(offer_id="066773", ts=env.now - timedelta(hours=5), price=D(3300)))
        s.add(PriceSnapshot(offer_id="066773", ts=env.now - timedelta(hours=1), price=D(3000)))
        state.put(s, state.ROLLBACK_REQUEST, "3")
    rep = await env.engine.run_cycle()
    assert [p["price"] for p in env.fake.imports] == ["3300.00"]
    assert "откат" in rep.message
    assert env.changes()[0].source == "rollback"


async def test_rollback_never_below_margin_floor(env):
    env.product(target="", cost=1500)
    set_setting(env.sheet, "mode", "боевой")
    with env.db.session() as s:
        s.add(PriceSnapshot(offer_id="066773", ts=env.now - timedelta(hours=5), price=D(500)))
        state.put(s, state.ROLLBACK_REQUEST, "3")
    await env.engine.run_cycle()
    assert env.fake.imports and D(env.fake.imports[0]["price"]) > D(500)


async def test_new_ozon_products_appended_to_margin_sheet(env):
    env.product()
    env.fake.add("NEW1", 999, 1000)
    rep = await env.engine.run_cycle()
    assert rep.n_new_products == 1
    oids = [r[0] for r in env.sheet.data[MARGIN.title][1:] if r and r[0]]
    assert "NEW1" in oids
    with env.db.session() as s:
        assert s.scalar(select(Cycle.status)) == "ok"


async def test_cycle_failure_is_reported_not_raised(env):
    env.product()
    import httpx

    env.fake.fail_next = [httpx.Response(400, json={"code": 3, "message": "bad"})]
    rep = await env.engine.run_cycle()
    assert rep.status == "failed"
    assert any("Ошибка цикла" in t for t in env.notifier.sent)


def test_rules_target_matching():
    r = lambda t: RuleRow("1", t, RuleCondition.WEEKDAY, "пн", RuleAction.PLUS_PCT, D(1), 1, True)  # noqa: E731
    rules = [r("066773"), r("все"), r(""), r("grp"), r("other")]
    got = rules_for(rules, "066773", "grp", None)
    assert [x.target for x in got] == ["066773", "все", "", "grp"]


def test_effective_live():
    assert state.effective_live(True, None) and not state.effective_live(True, "dry")
    assert state.effective_live(False, "live") and not state.effective_live(False, None)
