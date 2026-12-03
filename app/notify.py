"""Unsolicited Telegram messages from the worker (errors, alerts, approvals).

Sent through the Bot API directly (the bot process handles button callbacks).
One message per event: dedup by key within a window, stored in the DB (Notification).
"""

from __future__ import annotations

import logging
from datetime import timedelta

import httpx
from sqlalchemy import delete

from app.db.models import Notification, utcnow
from app.db.session import Database

log = logging.getLogger(__name__)
API = "https://api.telegram.org"


class Notifier:
    def __init__(
        self, db: Database, token: str, chat_ids: list[int | str], http: httpx.AsyncClient | None = None
    ):
        self.db, self.token, self.chat_ids = db, token, [c for c in chat_ids if c]
        self._http = http or httpx.AsyncClient(timeout=20)
        self.sent: list[str] = []  # for tests/introspection

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_ids)

    def _seen(self, key: str, window: timedelta) -> bool:
        with self.db.session() as s:
            row = s.get(Notification, key)
            now = utcnow()
            if row and row.sent_at.tzinfo is None:
                row.sent_at = row.sent_at.replace(tzinfo=now.tzinfo)
            if row and now - row.sent_at < window:
                return True
            if row:
                row.sent_at = now
            else:
                s.add(Notification(key=key[:160], sent_at=now))
            return False

    async def send(
        self,
        text: str,
        key: str | None = None,
        window: timedelta = timedelta(hours=24),
        buttons: list[list[tuple[str, str]]] | None = None,
    ) -> int | None:
        """Returns Telegram message_id of the first delivery (or None if deduped/disabled)."""
        if key and self._seen(key, window):
            return None
        self.sent.append(text)
        if not self.enabled:
            log.info("TG (disabled): %s", text)
            return None
        body: dict = {"text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            body["reply_markup"] = {
                "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
            }
        msg_id = None
        for chat in self.chat_ids:
            try:
                url = f"{API}/bot{self.token}/sendMessage"
                r = await self._http.post(url, json={"chat_id": chat, **body})
                data = r.json()
                if data.get("ok") and msg_id is None:
                    msg_id = data["result"]["message_id"]
                elif not data.get("ok"):
                    log.warning("Telegram sendMessage failed: %s", data.get("description"))
            except httpx.HTTPError as e:
                log.warning("Telegram unreachable: %s", type(e).__name__)
        return msg_id

    def prune(self, older_than: timedelta = timedelta(days=30)) -> None:
        with self.db.session() as s:
            s.execute(delete(Notification).where(Notification.sent_at < utcnow() - older_than))

    async def aclose(self) -> None:
        await self._http.aclose()
