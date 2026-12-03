"""Worker process (Railway service «worker»): runs the repricing cycle around the clock.

    python -m app.worker

Interval comes from «Настройки» and is re-read every cycle. The bot can request an immediate run
(/run, rollback, approvals) through the DB; the worker checks for that every few seconds.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta

from app import state
from app.config import MSK, get_settings
from app.db.session import Database
from app.engine.cycle import Engine
from app.logging_setup import setup_logging
from app.notify import Notifier
from app.ozon.client import OzonClient
from app.sheets.backend import GspreadBackend
from app.sheets.schema import SETTINGS

log = logging.getLogger("worker")
POLL_S = 10
MISSING_RETRY_S = 300


def open_sheet(settings) -> GspreadBackend:
    import gspread

    from app.sheets import template

    gc = gspread.service_account_from_dict(settings.google_credentials_info())
    ss = gc.open_by_key(settings.google_sheet_id)
    titles = {ws.title for ws in ss.worksheets()}
    if SETTINGS.title not in titles:
        log.info("Sheet has no «%s» — building the template", SETTINGS.title)
        template.build(ss)
    return GspreadBackend(ss)


def missing_config(s) -> list[str]:
    need = {
        "OZON_CLIENT_ID": s.ozon_client_id.get_secret_value(),
        "OZON_API_KEY": s.ozon_api_key.get_secret_value(),
        "GOOGLE_SHEET_ID": s.google_sheet_id,
        "GOOGLE_SA_JSON": s.google_sa_json.get_secret_value(),
    }
    return [k for k, v in need.items() if not v]


async def run(stop: asyncio.Event) -> None:
    s = get_settings()
    setup_logging(s.log_level, s.secret_values(), s.log_file)
    while missing := missing_config(s):
        log.error("Не заданы переменные: %s. Добавьте их в Railway → Variables.", ", ".join(missing))
        try:
            await asyncio.wait_for(stop.wait(), MISSING_RETRY_S)
            return
        except TimeoutError:
            get_settings.cache_clear()
            s = get_settings()

    db = Database(s.database_url)
    chats = [*s.telegram_allowed_user_ids]
    notifier = Notifier(db, s.telegram_bot_token.get_secret_value(), chats)
    sheet = await asyncio.to_thread(open_sheet, s)
    async with OzonClient(
        s.ozon_client_id.get_secret_value(), s.ozon_api_key.get_secret_value(), s.ozon_base_url, s.ozon_rps
    ) as ozon:
        engine = Engine(db, ozon, sheet, notifier, s.ozon_max_price_updates_per_hour)
        await notifier.send("🟢 Репрайсер запущен", key="started", window=timedelta(minutes=30))
        next_run = datetime.now(MSK)
        while not stop.is_set():
            with db.session() as ses:
                asap = bool(state.get(ses, state.RUN_NOW) or state.get(ses, state.ROLLBACK_REQUEST))
                if asap:
                    state.delete(ses, state.RUN_NOW)
                asap = asap or _has_approved(ses)
            now = datetime.now(MSK)
            if asap or now >= next_run:
                try:
                    rep = await engine.run_cycle()
                    interval = rep.interval_min
                except Exception:  # e.g. Google Sheets unavailable: retry soon, never die
                    log.exception("Cycle crashed")
                    interval = 2
                next_run = datetime.now(MSK) + timedelta(minutes=interval)
            try:
                await asyncio.wait_for(stop.wait(), POLL_S)
            except TimeoutError:
                pass
    await notifier.aclose()
    log.info("Worker stopped")


def _has_approved(ses) -> bool:
    from sqlalchemy import select

    from app.db.models import Approval, ChangeStatus, PriceChange

    q = (
        select(Approval.id)
        .join(PriceChange, PriceChange.id == Approval.change_id)
        .where(Approval.decision == "approved", PriceChange.status == ChangeStatus.PENDING)
        .limit(1)
    )
    return ses.scalar(q) is not None


def main() -> None:
    async def _main():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
