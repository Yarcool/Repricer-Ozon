"""Free-text questions and commands in Telegram → Claude Code (subscription) → answer + proposed actions.

Claude gets a compact snapshot of the repricer (no secrets), answers in Russian and may propose
actions from app/ai/actions.py. Each action is validated by code and applied only after «Подтвердить».
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from decimal import Decimal

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import ValidationError

from app import state
from app.ai.actions import AiAction, Invalid, Validated, validate
from app.ai.claude_runner import ERROR_TEXT, ClaudeRunner
from app.bot.service import BotService
from app.db.session import Database
from app.sheets.backend import SheetBackend
from app.sheets.schema import MARGIN, STRATEGIES
from app.sheets.writer import set_product_cells, set_setting

log = logging.getLogger(__name__)
PENDING_PREFIX = "ai:"

SYSTEM = """Ты — аналитик репрайсера Ozon продавца (УСН 15%, без НДС). Отвечай по-русски, коротко и по делу.
Ты НЕ меняешь цены. Цены считает детерминированный движок с предохранителями (пол маржи, МРЦ, шаг, лимиты).
Ты можешь объяснить решения движка по данным снимка и предложить изменения НАСТРОЕК — владелец подтвердит кнопкой.

Ответ — строго один JSON-объект без markdown:
{"answer": "текст для владельца (до 1200 знаков)", "actions": [ ... до 5 действий ... ]}

Допустимые действия (только если владелец просит что-то изменить или это явно нужно):
{"type":"set_min_margin","offer_id":"...","value":"10%"}      мин. маржа товара (пусто = по умолчанию)
{"type":"set_target_margin","offer_id":"...","value":"25%"}   целевая маржа
{"type":"set_drr","offer_id":"...","value":"7%"}               ДРР товара
{"type":"set_cost","offer_id":"...","value":540}               себестоимость, ₽
{"type":"set_strategy","offer_id":"...","value":"Маржинальность"}  МРЦ|Маржинальность|Кросс-цена|Правила|Карта цен|Конкуренты
{"type":"set_active","offer_id":"...","value":true}            управление ценой вкл/выкл
{"type":"set_floor"|"set_ceiling"|"set_mrc","offer_id":"...","value":1490}
{"type":"set_setting","key":"max_step|daily_limit|anomaly|interval_min|default_min_margin|default_target_margin|default_drr|floor_raise_daily_pct|no_raise_drr_below","value":"..."}
{"type":"stop"} {"type":"resume"} {"type":"run"} {"type":"dry_run"} {"type":"live"} {"type":"rollback","value":3}

Не выдумывай данные: если в снимке нет нужного — так и скажи. Без действий — "actions": []."""


def extract_json(text: str) -> dict | None:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            return None
    return None


def snapshot(svc: BotService, limit_products: int = 120) -> str:
    st = svc.status()
    names = svc.names()
    with svc.db.session() as s:
        states = state.product_states(s)
    products = []
    for oid, ps in list(states.items())[:limit_products]:
        info = json.loads(ps["info"]) if ps.get("info") else {}
        if info:
            products.append({"offer_id": oid, "name": names.get(oid, "")[:50], **{
                k: info.get(k) for k in ("price", "new", "status", "floor", "margin", "strategy", "reason", "alerts")
            }})  # fmt: skip
    unmanaged = [o for o in names if o not in states][:200]
    changes = [
        {"ts": c.ts.isoformat()[:16], "offer_id": c.offer_id, "old": str(c.old_price), "new": str(c.new_price),
         "status": c.status.value, "reason": c.reason[:160]}
        for c in svc.changes_since(48)[-40:]
    ]  # fmt: skip
    return json.dumps(
        {
            "status": st,
            "managed_products": products,
            "unmanaged_offer_ids": unmanaged,
            "recent_changes": changes,
        },
        ensure_ascii=False,
        default=str,
    )


class Assistant:
    def __init__(self, runner: ClaudeRunner, db: Database, svc: BotService, sheet_factory):
        self.runner, self.db, self.svc = runner, db, svc
        self._sheet_factory = sheet_factory
        self._sheet: SheetBackend | None = None

    async def sheet(self) -> SheetBackend:
        if self._sheet is None:
            self._sheet = await asyncio.to_thread(self._sheet_factory)
        return self._sheet

    async def handle_text(self, m: Message, text: str) -> bool:
        if not self.runner.available:
            return False
        wait = await m.answer("🤔 Думаю…")
        prompt = f"Снимок репрайсера (JSON):\n{snapshot(self.svc)}\n\nСообщение владельца:\n{text}"
        res = await self.runner.ask(prompt, SYSTEM)
        if not res.ok:
            await wait.edit_text(ERROR_TEXT.get(res.error or "failed", ERROR_TEXT["failed"]))
            return True
        data = extract_json(res.text) or {"answer": res.text, "actions": []}
        answer = str(data.get("answer") or "").strip()[:3500] or "—"
        valid, problems = self.check(data.get("actions") or [])
        await wait.edit_text(answer)
        if problems:
            await m.answer("Не могу выполнить:\n" + "\n".join("• " + p for p in problems))
        if valid:
            pid = uuid.uuid4().hex[:12]
            with self.db.session() as s:
                state.put_json(s, PENDING_PREFIX + pid, [v.model_dump(mode="json") for v in valid])
            await m.answer(
                "Предлагаю:\n" + "\n".join("• " + v.text for v in valid),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"ai:ok:{pid}"),
                    InlineKeyboardButton(text="❌ Отмена", callback_data=f"ai:no:{pid}"),
                ]]),
            )  # fmt: skip
        return True

    def check(self, raw: list) -> tuple[list[Validated], list[str]]:
        known = set(self.svc.names())
        valid, problems = [], []
        for item in raw[:5]:
            try:
                valid.append(validate(AiAction.model_validate(item), known))
            except (ValidationError, Invalid) as e:
                problems.append(str(e).splitlines()[0][:160])
        return valid, problems

    async def apply(self, items: list[Validated]) -> list[str]:
        done = []
        for v in items:
            a = v.action
            try:
                if a.type == "stop":
                    self.svc.set_stopped(True)
                elif a.type == "resume":
                    self.svc.set_stopped(False)
                elif a.type == "run":
                    self.svc.run_now()
                elif a.type == "dry_run":
                    self.svc.set_mode("dry")
                elif a.type == "live":
                    self.svc.set_mode("live")
                elif a.type == "rollback":
                    self.svc.request_rollback(float(v.cells["hours"]))
                elif v.sheet == "settings":
                    sh = await self.sheet()
                    for k, val in v.cells.items():
                        await asyncio.to_thread(set_setting, sh, k, _cell(val))
                elif v.sheet in (MARGIN.title, STRATEGIES.title):
                    sh = await self.sheet()
                    spec = MARGIN if v.sheet == MARGIN.title else STRATEGIES
                    cells = {k: _cell(val) for k, val in v.cells.items()}
                    await asyncio.to_thread(set_product_cells, sh, spec, a.offer_id, cells)
                done.append("✅ " + v.text)
            except Exception as e:
                log.exception("AI action failed")
                done.append(f"❌ {v.text}: {type(e).__name__}")
        if any(v.sheet for v in items):
            self.svc.run_now()
        return done

    def router(self) -> Router:
        r = Router()

        @r.callback_query(F.data.startswith(PENDING_PREFIX))
        async def confirm(c: CallbackQuery):
            _, verdict, pid = c.data.split(":")
            with self.db.session() as s:
                raw = state.get_json(s, PENDING_PREFIX + pid)
                state.delete(s, PENDING_PREFIX + pid)
            base = c.message.text or ""
            if raw is None:
                await c.message.edit_text(base + "\n\n— уже решено")
            elif verdict != "ok":
                await c.message.edit_text(base + "\n\n❌ Отменено")
            else:
                items = [Validated.model_validate(x) for x in raw]
                res = await self.apply(items)
                await c.message.edit_text("Сделано:\n" + "\n".join(res))
            await c.answer()

        return r


def _cell(v):
    if isinstance(v, str):
        try:
            return float(Decimal(v))
        except Exception:
            return v
    return float(v) if isinstance(v, Decimal) else v


def make_assistant(settings, db: Database, svc: BotService) -> Assistant | None:
    token = settings.claude_code_oauth_token.get_secret_value()
    if not token:
        log.warning("CLAUDE_CODE_OAUTH_TOKEN не задан — ассистент выключен, кнопки работают")
        return None
    runner = ClaudeRunner(token, settings.claude_bin, settings.claude_timeout_s)

    def sheet_factory() -> SheetBackend:
        from app.worker import open_sheet

        return open_sheet(settings)

    return Assistant(runner, db, svc, sheet_factory)
