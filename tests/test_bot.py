"""Bot service and texts on top of a real cycle (fake Ozon + SQLite)."""

from decimal import Decimal as D

from openpyxl import load_workbook

from app import state
from app.bot import texts
from app.bot.handlers import build_router
from app.bot.service import BotService
from app.db.models import Approval, ChangeStatus, PriceChange
from tests.test_cycle import env, set_setting  # noqa: F401  (fixture)


async def test_status_card_report_after_cycle(env):  # noqa: F811
    env.product()
    await env.engine.run_cycle()
    svc = BotService(env.db)
    st = svc.status()
    t = texts.status_text(st)
    assert "тестовый" in t and "Изменено: 1" in t
    card = svc.card("066773")
    ct = texts.card_text(card)
    assert "Маржа сейчас" in ct and "Стратегия: Маржинальность" in ct and "3000" in ct
    assert [p.offer_id for p in svc.find("товар 066")] == ["066773"]  # by name
    rep = texts.report_text(svc.changes_since(10**5), svc.names(), 0, "Отчёт")  # test clock is fixed
    assert "тест: 1" in rep and "вниз: 1" in rep
    wb = load_workbook(__import__("io").BytesIO(svc.xlsx(10**5)))
    assert wb.active.max_row == 2


async def test_controls_write_state_for_worker(env):  # noqa: F811
    env.product()
    svc = BotService(env.db)
    svc.set_stopped(True)
    assert (await env.engine.run_cycle()).status == "stopped"
    assert "ОСТАНОВЛЕН" in texts.status_text(svc.status())
    svc.set_stopped(False)
    svc.set_mode("live")
    rep = await env.engine.run_cycle()
    assert rep.mode == "live" and env.fake.imports
    svc.set_mode(None)
    with env.db.session() as s:
        assert state.get(s, state.MODE_OVERRIDE) is None
    svc.request_rollback(3)
    with env.db.session() as s:
        assert state.get(s, state.ROLLBACK_REQUEST) == "3"


async def test_approval_decided_once(env):  # noqa: F811
    with env.db.session() as s:
        ch = PriceChange(
            offer_id="1", strategy="x", old_price=D(1), new_price=D(2), status=ChangeStatus.PENDING
        )
        s.add(ch)
        s.flush()
        s.add(Approval(change_id=ch.id))
        cid = ch.id
    svc = BotService(env.db)
    assert svc.decide_approval(cid, False) is not None
    assert svc.decide_approval(cid, True) is None  # second click does nothing
    with env.db.session() as s:
        assert s.get(PriceChange, cid).status == ChangeStatus.REJECTED


def test_router_builds():
    r = build_router(BotService.__new__(BotService), "")
    assert r.message.handlers and r.callback_query.handlers
