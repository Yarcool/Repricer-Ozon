"""Shared key-value state in the DB (AppState): bot overrides, worker requests, per-product state.

The worker and the bot are separate processes on Railway; the DB is the only channel between them.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AppState, utcnow

STOPPED = "stopped"  # "1" = global kill switch from the bot (/stop)
MODE_OVERRIDE = "mode_override"  # "dry" | "live" | absent (= take the mode from the sheet)
ROLLBACK_REQUEST = "rollback_request"  # hours, set by the bot, consumed by the worker
RUN_NOW = "run_now"  # "1" = run a cycle as soon as possible
LAST_CYCLE = "last_cycle"  # JSON summary of the last cycle
SALES_CACHE = "sales_cache"  # JSON: analytics cache (1 request/min limit at Ozon)
ACTIONS_CHECK_AT = "actions_check_at"
PRODUCT_PREFIX = "ps:"  # per-product engine state


def get(s: Session, key: str, default: str | None = None) -> str | None:
    row = s.get(AppState, key)
    return row.value if row else default


def put(s: Session, key: str, value: str) -> None:
    row = s.get(AppState, key)
    if row:
        row.value = value
        row.updated_at = utcnow()
    else:
        s.add(AppState(key=key, value=value))


def delete(s: Session, key: str) -> None:
    row = s.get(AppState, key)
    if row:
        s.delete(row)


def get_json(s: Session, key: str, default=None):
    v = get(s, key)
    if v is None:
        return default
    try:
        return json.loads(v)
    except ValueError:
        return default


def put_json(s: Session, key: str, value) -> None:
    put(s, key, json.dumps(value, ensure_ascii=False, default=str))


def product_states(s: Session) -> dict[str, dict[str, str]]:
    rows = s.scalars(select(AppState).where(AppState.key.like(PRODUCT_PREFIX + "%"))).all()
    out = {}
    for r in rows:
        try:
            out[r.key[len(PRODUCT_PREFIX) :]] = json.loads(r.value)
        except ValueError:
            continue
    return out


def save_product_state(s: Session, offer_id: str, st: dict[str, str]) -> None:
    key = PRODUCT_PREFIX + offer_id
    if st:
        put_json(s, key, st)
    else:
        delete(s, key)


def effective_live(sheet_live: bool, override: str | None) -> bool:
    """Bot override wins when set; otherwise the sheet decides."""
    if override == "dry":
        return False
    if override == "live":
        return True
    return sheet_live


def updated_at(s: Session, key: str) -> datetime | None:
    row = s.get(AppState, key)
    return row.updated_at if row else None
