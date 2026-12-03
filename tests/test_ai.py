"""Claude assistant: subscription-only runner, strict action validation, confirmed application."""

import json
import os
import stat
from decimal import Decimal as D

import pytest

from app import state
from app.ai.actions import AiAction, Invalid, validate
from app.ai.assistant import Assistant, extract_json, snapshot
from app.ai.claude_runner import ClaudeRunner, build_cmd, child_env, parse_output
from app.bot.service import BotService
from app.sheets.schema import MARGIN, SETTINGS, STRATEGIES
from tests.test_cycle import env  # noqa: F401


def test_child_env_strips_api_keys():
    e = child_env("tok", {"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "y", "ANTHROPIC_AUTH_TOKEN": "z", "PATH": "/bin"})
    assert "ANTHROPIC_API_KEY" not in e and "OPENAI_API_KEY" not in e and "ANTHROPIC_AUTH_TOKEN" not in e
    assert e["CLAUDE_CODE_OAUTH_TOKEN"] == "tok" and e["PATH"] == "/bin"


def test_cmd_has_no_tools_and_no_bare():
    cmd = build_cmd("claude", "hi", "sys")
    assert cmd[:3] == ["claude", "-p", "hi"]
    assert "--bare" not in cmd  # bare mode would require an API key
    i = cmd.index("--tools")
    assert cmd[i + 1] == ""
    assert cmd[cmd.index("--output-format") + 1] == "json"


def test_parse_output():
    ok = parse_output(json.dumps({"type": "result", "is_error": False, "result": "привет"}), "", 0)
    assert ok.ok and ok.text == "привет"
    lim = parse_output(json.dumps({"is_error": True, "result": "Claude usage limit reached"}), "", 1)
    assert lim.error == "limit"
    auth = parse_output("", "Invalid API key · Please run /login", 1)
    assert auth.error == "auth"
    assert parse_output("garbage", "", 1).error == "failed"


async def test_runner_with_fake_cli(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ -n "$ANTHROPIC_API_KEY" ]; then echo \'{"is_error":true,"result":"api key used"}\'; exit 1; fi\n'
        'echo \'{"type":"result","is_error":false,"result":"{\\"answer\\":\\"ок\\",\\"actions\\":[]}"}\'\n'
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    os.environ["ANTHROPIC_API_KEY"] = "must-be-stripped"
    try:
        res = await ClaudeRunner("tok", str(fake), timeout_s=10).ask("q", "s")
    finally:
        del os.environ["ANTHROPIC_API_KEY"]
    assert res.ok and extract_json(res.text)["answer"] == "ок"


def test_extract_json_variants():
    assert extract_json('```json\n{"answer":"a","actions":[]}\n```')["answer"] == "a"
    assert extract_json('Вот: {"answer":"b"} конец')["answer"] == "b"
    assert extract_json("просто текст") is None


@pytest.mark.parametrize(
    "item,cells",
    [
        ({"type": "set_min_margin", "offer_id": "A", "value": "10%"}, {"min_margin": D("0.1")}),
        ({"type": "set_min_margin", "offer_id": "A", "value": 12}, {"min_margin": D("0.12")}),
        ({"type": "set_cost", "offer_id": "A", "value": "540,5"}, {"cost": D("540.5")}),
        ({"type": "set_strategy", "offer_id": "A", "value": "мрц"}, {"strategy": "МРЦ"}),
        ({"type": "set_setting", "key": "max_step", "value": "3%"}, {"max_step": D("0.03")}),
    ],
)
def test_validate_ok(item, cells):
    assert validate(AiAction.model_validate(item), {"A"}).cells == cells


@pytest.mark.parametrize(
    "item",
    [
        {"type": "set_min_margin", "offer_id": "NOPE", "value": "10%"},
        {"type": "set_min_margin", "offer_id": "A", "value": "95%"},
        {"type": "set_setting", "key": "mode", "value": "боевой"},  # mode only via explicit live action
        {"type": "set_setting", "key": "max_step", "value": "80%"},
        {"type": "set_strategy", "offer_id": "A", "value": "демпинг"},
        {"type": "rollback", "value": 500},
        {"type": "set_cost", "offer_id": "A", "value": "-1"},
    ],
)
def test_validate_rejects(item):
    with pytest.raises(Invalid):
        validate(AiAction.model_validate(item), {"A"})


def test_unknown_action_type_rejected():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AiAction.model_validate({"type": "set_price", "offer_id": "A", "value": 1})  # no such action


async def test_confirmed_actions_edit_sheet_and_state(env):  # noqa: F811
    env.product()
    await env.engine.run_cycle()
    svc = BotService(env.db)
    asst = Assistant(ClaudeRunner(""), env.db, svc, lambda: env.sheet)
    valid, problems = asst.check([
        {"type": "set_min_margin", "offer_id": "066773", "value": "12%"},
        {"type": "set_strategy", "offer_id": "066773", "value": "МРЦ"},
        {"type": "set_setting", "key": "max_step", "value": "3%"},
        {"type": "stop"},
        {"type": "set_price", "offer_id": "066773", "value": 1},
    ])
    assert len(valid) == 4 and len(problems) == 1
    res = await asst.apply(valid)
    assert all(r.startswith("✅") for r in res)
    m = env.sheet.data[MARGIN.title]
    assert m[1][MARGIN.col_index("min_margin")] == 0.12
    s_rows = env.sheet.data[STRATEGIES.title]
    row = next(r for r in s_rows if r[0] == "066773")
    assert row[STRATEGIES.col_index("strategy")] == "МРЦ"
    st = next(r for r in env.sheet.data[SETTINGS.title] if r[0] == "max_step")
    assert st[2] == 0.03
    with env.db.session() as s:
        assert state.get(s, state.STOPPED) == "1"
    # the engine reads the new settings on the next cycle
    from app.sheets.reader import read_config

    cfg = read_config(env.sheet)
    assert cfg.margins["066773"].min_margin == D("0.12") and cfg.settings.max_step == D("0.03")


async def test_snapshot_has_no_secrets(env):  # noqa: F811
    env.product()
    await env.engine.run_cycle()
    snap = json.loads(snapshot(BotService(env.db)))
    assert snap["managed_products"][0]["offer_id"] == "066773"
    assert "api" not in json.dumps(snap).lower()
