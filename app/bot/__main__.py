"""Bot process (Railway service «bot»):  python -m app.bot

Long polling, owner-only. Daily report at 9:00 MSK.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BufferedInputFile

from app.bot import texts
from app.bot.handlers import AllowlistMiddleware, build_router
from app.bot.service import BotService
from app.config import MSK, get_settings
from app.db.session import Database
from app.logging_setup import setup_logging
from app.notify import Notifier

log = logging.getLogger("bot")
REPORT_HOUR = 9

COMMANDS = [
    BotCommand(command="status", description="Статус"),
    BotCommand(command="price", description="Товар: /price 066773"),
    BotCommand(command="report", description="Отчёт за сутки"),
    BotCommand(command="dryrun", description="Тестовый режим: on / off"),
    BotCommand(command="stop", description="Аварийная остановка"),
    BotCommand(command="resume", description="Запустить снова"),
    BotCommand(command="rollback", description="Откат цен: /rollback 3"),
    BotCommand(command="run", description="Цикл сейчас"),
]


async def daily_report(bot: Bot, svc: BotService, notifier: Notifier, chats: list[int]) -> None:
    while True:
        now = datetime.now(MSK)
        nxt = now.replace(hour=REPORT_HOUR, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        if notifier._seen(f"daily:{nxt.date()}", timedelta(hours=20)):
            continue
        try:
            changes = svc.changes_since(24)
            text = (
                texts.status_text(svc.status())
                + "\n\n"
                + texts.report_text(
                    changes, svc.names(), len(svc.below_floor()), f"Отчёт на {nxt:%d.%m} 9:00"
                )
            )
            for chat in chats:
                await bot.send_message(chat, text)
                if changes:
                    await bot.send_document(
                        chat, BufferedInputFile(svc.xlsx(24), filename=f"repricer_{nxt:%Y%m%d}.xlsx")
                    )
        except Exception:
            log.exception("Daily report failed")


async def main() -> None:
    s = get_settings()
    setup_logging(s.log_level, s.secret_values(), s.log_file)
    token = s.telegram_bot_token.get_secret_value()
    if not token or not s.telegram_allowed_user_ids:
        log.error("Не заданы TELEGRAM_BOT_TOKEN / TELEGRAM_ALLOWED_USER_IDS — добавьте в Railway → Variables")
        await asyncio.Event().wait()  # idle instead of a crash loop; fix the variables and redeploy

    db = Database(s.database_url)
    svc = BotService(db)
    notifier = Notifier(db, "", [])  # dedup store only
    sheet_url = f"https://docs.google.com/spreadsheets/d/{s.google_sheet_id}" if s.google_sheet_id else ""

    free_text = None
    try:  # stage 7: Claude Code assistant (subscription). Optional: the bot works without it.
        from app.ai.assistant import make_text_handler

        free_text = make_text_handler(s, db, svc)
    except ImportError:
        pass

    bot = Bot(token)
    dp = Dispatcher()
    router = build_router(svc, sheet_url, free_text)
    mw = AllowlistMiddleware(set(s.telegram_allowed_user_ids))
    router.message.outer_middleware(mw)
    router.callback_query.outer_middleware(mw)
    dp.include_router(router)
    await bot.set_my_commands(COMMANDS)
    report_task = asyncio.create_task(daily_report(bot, svc, notifier, s.telegram_allowed_user_ids))
    log.info("Bot started")
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        report_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
