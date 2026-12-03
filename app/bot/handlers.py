"""Telegram UI: main menu buttons, commands, inline confirmations. Owner-only (allowlist by user_id)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
)

from app.bot import texts
from app.bot.service import BotService
from app.config import MSK

log = logging.getLogger(__name__)

B_STATUS, B_PRODUCT, B_MODE, B_STOP, B_START = "📊 Статус", "🔍 Товар", "🧪 Режим", "⛔ Стоп", "▶️ Старт"
B_ROLLBACK, B_REPORT, B_SHEET, B_RUN = "↩️ Откат", "📄 Отчёт", "⚙️ Таблица", "🔄 Цикл сейчас"

MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=B_STATUS), KeyboardButton(text=B_PRODUCT), KeyboardButton(text=B_REPORT)],
        [KeyboardButton(text=B_MODE), KeyboardButton(text=B_STOP), KeyboardButton(text=B_START)],
        [KeyboardButton(text=B_ROLLBACK), KeyboardButton(text=B_RUN), KeyboardButton(text=B_SHEET)],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in r] for r in rows]
    )


class AllowlistMiddleware(BaseMiddleware):
    """Silently ignores everyone except the owner(s)."""

    def __init__(self, allowed: set[int]):
        self.allowed = allowed

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None or user.id not in self.allowed:
            log.warning("Ignored update from user %s", getattr(user, "id", None))
            return None
        return await handler(event, data)


TextHandler = Callable[[Message, str], Awaitable[bool]]


def build_router(svc: BotService, sheet_url: str, free_text: TextHandler | None = None) -> Router:
    r = Router()

    # --- menu ------------------------------------------------------------------------------
    @r.message(CommandStart())
    async def start(m: Message):
        await m.answer(
            "Репрайсер Ozon. Кнопки внизу. Можно прислать артикул (offer_id) или часть названия.",
            reply_markup=MENU,
        )

    @r.message(Command("status"))
    @r.message(F.text == B_STATUS)
    async def status(m: Message):
        await m.answer(texts.status_text(svc.status()), reply_markup=MENU)

    @r.message(F.text == B_PRODUCT)
    async def product_hint(m: Message):
        await m.answer("Пришлите артикул (offer_id) или часть названия товара")

    @r.message(Command("price"))
    async def price_cmd(m: Message, command: CommandObject):
        if not command.args:
            await m.answer("Формат: /price 066773")
            return
        await show_products(m, command.args)

    async def show_products(m: Message, query: str) -> bool:
        found = svc.find(query)
        if not found:
            return False
        if len(found) == 1:
            card = svc.card(found[0].offer_id)
            await m.answer(texts.card_text(card))
        else:
            await m.answer(
                "Нашлось несколько:",
                reply_markup=kb(*[[(f"{p.offer_id} {p.name[:30]}", f"pc:{p.offer_id}")] for p in found]),
            )
        return True

    @r.callback_query(F.data.startswith("pc:"))
    async def product_cb(c: CallbackQuery):
        card = svc.card(c.data[3:])
        await c.message.answer(texts.card_text(card) if card else "Не найден")
        await c.answer()

    # --- mode ------------------------------------------------------------------------------
    @r.message(F.text == B_MODE)
    async def mode(m: Message):
        st = svc.status()
        now = texts.MODE_RU.get(st["last"].get("mode"), "—")
        src = "задан в боте" if st["override"] else "как в таблице"
        await m.answer(
            f"Сейчас: {now} ({src}).\nВыберите режим:",
            reply_markup=kb(
                [("🧪 Тестовый", "mode:dry"), ("✅ Боевой", "mode:live?")],
                [("📋 Как в таблице", "mode:sheet")],
            ),
        )

    @r.message(Command("dryrun"))
    async def dryrun_cmd(m: Message, command: CommandObject):
        arg = (command.args or "").strip().lower()
        if arg == "on":
            svc.set_mode("dry")
            await m.answer("🧪 Тестовый режим: цены только считаются, в Ozon ничего не уходит")
        elif arg == "off":
            await m.answer("Включить боевой режим? Цены начнут меняться в Ozon.",
                           reply_markup=kb([("✅ Да, включить", "mode:live"), ("Отмена", "x")]))  # fmt: skip
        else:
            await m.answer("Формат: /dryrun on или /dryrun off")

    @r.callback_query(F.data.startswith("mode:"))
    async def mode_cb(c: CallbackQuery):
        v = c.data[5:]
        if v == "live?":
            await c.message.edit_text(
                "Включить боевой режим? Цены начнут меняться в Ozon.",
                reply_markup=kb([("✅ Да, включить", "mode:live"), ("Отмена", "x")]),
            )
        elif v == "live":
            svc.set_mode("live")
            await c.message.edit_text("✅ Боевой режим включён. Цены отправляются в Ozon.")
        elif v == "dry":
            svc.set_mode("dry")
            await c.message.edit_text("🧪 Тестовый режим: цены только считаются")
        elif v == "sheet":
            svc.set_mode(None)
            await c.message.edit_text("📋 Режим берётся из таблицы («Настройки» → Режим)")
        await c.answer()

    @r.callback_query(F.data == "x")
    async def cancel(c: CallbackQuery):
        await c.message.edit_text("Отменено")
        await c.answer()

    # --- stop / start / run -------------------------------------------------------------------
    @r.message(Command("stop"))
    @r.message(F.text == B_STOP)
    async def stop(m: Message):
        svc.set_stopped(True)
        await m.answer("⛔ Остановлено. Цены не меняются, пока не нажмёте ▶️ Старт.")

    @r.message(Command("resume"))
    @r.message(F.text == B_START)
    async def resume(m: Message):
        svc.set_stopped(False)
        await m.answer("▶️ Запущено. Цикл начнётся в течение минуты.")

    @r.message(Command("run"))
    @r.message(F.text == B_RUN)
    async def run(m: Message):
        svc.run_now()
        await m.answer("🔄 Цикл запустится в течение 10–20 секунд")

    # --- rollback ------------------------------------------------------------------------------
    @r.message(Command("rollback"))
    @r.message(F.text == B_ROLLBACK)
    async def rollback(m: Message, command: CommandObject | None = None):
        arg = command.args if command else None
        if arg and re.fullmatch(r"\d+(\.\d+)?", arg.strip()):
            h = arg.strip()
            await m.answer(f"Вернуть цены, какие были {h} ч назад?",
                           reply_markup=kb([("↩️ Да, откатить", f"rb:ok:{h}"), ("Отмена", "x")]))  # fmt: skip
            return
        await m.answer(
            "На сколько часов назад вернуть цены?",
            reply_markup=kb(
                [("1 ч", "rb:1"), ("3 ч", "rb:3"), ("6 ч", "rb:6"), ("24 ч", "rb:24")], [("Отмена", "x")]
            ),
        )

    @r.callback_query(F.data.startswith("rb:"))
    async def rollback_cb(c: CallbackQuery):
        parts = c.data.split(":")
        if parts[1] == "ok":
            svc.request_rollback(float(parts[2]))
            await c.message.edit_text(
                f"↩️ Откат на {parts[2]} ч запрошен. Цены ниже пола маржи и МРЦ не опускаются. "
                "Итог придёт в статусе."
            )
        else:
            await c.message.edit_text(
                f"Вернуть цены, какие были {parts[1]} ч назад?",
                reply_markup=kb([("↩️ Да, откатить", f"rb:ok:{parts[1]}"), ("Отмена", "x")]),
            )
        await c.answer()

    # --- approvals (buttons under worker's anomaly messages) ----------------------------------
    @r.callback_query(F.data.startswith("ap:"))
    async def approval_cb(c: CallbackQuery):
        _, verdict, cid = c.data.split(":")
        ch = svc.decide_approval(int(cid), verdict == "ok")
        base = c.message.text or ""
        if ch is None:
            await c.message.edit_text(base + "\n\n— уже решено или истекло")
        elif verdict == "ok":
            await c.message.edit_text(base + "\n\n✅ Подтверждено, применю в течение минуты")
        else:
            await c.message.edit_text(base + "\n\n❌ Отклонено")
        await c.answer()

    # --- report / sheet -------------------------------------------------------------------------
    @r.message(Command("report"))
    @r.message(F.text == B_REPORT)
    async def report(m: Message):
        await send_report(m, svc, "Отчёт за сутки")

    @r.message(F.text == B_SHEET)
    async def sheet(m: Message):
        await m.answer(f"Настройки и себестоимость: {sheet_url}" if sheet_url else "Таблица не задана")

    # --- free text: offer_id / name, else Claude (stage 7) --------------------------------------
    @r.message(F.text)
    async def text(m: Message):
        q = m.text.strip()
        if len(q) <= 40 and await show_products(m, q):
            return
        if free_text and await free_text(m, q):
            return
        await m.answer("Не нашёл такой товар. Кнопки внизу, или /status /price /report /rollback")

    return r


async def send_report(m: Message, svc: BotService, title: str) -> None:
    changes = svc.changes_since(24)
    await m.answer(texts.report_text(changes, svc.names(), len(svc.below_floor()), title))
    if changes:
        name = f"repricer_{datetime.now(MSK):%Y%m%d_%H%M}.xlsx"
        await m.answer_document(BufferedInputFile(svc.xlsx(24), filename=name))
