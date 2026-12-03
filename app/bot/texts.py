"""Short Russian texts for the bot. Pure functions."""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from app.bot.service import ProductCard
from app.config import MSK
from app.db.models import ChangeStatus, PriceChange
from app.engine.cycle import aware

MODE_RU = {"live": "✅ боевой", "dry_run": "🧪 тестовый (цены не отправляются)"}
STATUS_RU = {
    ChangeStatus.APPLIED: "применено",
    ChangeStatus.DRY_RUN: "тест",
    ChangeStatus.BLOCKED: "заблокировано",
    ChangeStatus.ERROR: "ошибка",
    ChangeStatus.PENDING: "ждёт решения",
    ChangeStatus.REJECTED: "отклонено",
    ChangeStatus.SKIPPED: "заменено",
}


def _ts(iso: str | None) -> str:
    if not iso:
        return "—"
    return datetime.fromisoformat(iso).astimezone(MSK).strftime("%d.%m %H:%M")


def status_text(st: dict) -> str:
    last = st["last"]
    lines = []
    if st["stopped"]:
        lines.append("⛔ ОСТАНОВЛЕН (кнопка ▶️ Старт)")
    mode = MODE_RU.get(last.get("mode"), "—")
    if st["override"]:
        mode += " — задан в боте"
    lines.append(f"Режим: {mode}")
    if last:
        lines.append(f"Последний цикл: {_ts(last.get('ts'))}, {last.get('status')}")
        lines.append(
            f"Товаров: {last.get('products', 0)}, под управлением: {last.get('active', 0)}\n"
            f"Изменено: {last.get('changed', 0)}, ждут решения: {last.get('pending', 0)}, "
            f"ошибок: {last.get('errors', 0)}"
        )
        if last.get("message"):
            lines.append(f"ℹ️ {last['message']}")
    else:
        lines.append("Циклов ещё не было")
    lines.append(f"Изменений за сутки: {st['changes_24h']}, ждут подтверждения: {st['pending']}")
    return "\n".join(lines)


def card_text(c: ProductCard) -> str:
    i = c.info
    lines = [f"📦 {c.offer_id} {c.name[:60]}".strip()]
    if c.price:
        lines.append(f"Цена: {c.price} ₽")
    if i:
        if i.get("margin") is not None:
            lines.append(f"Маржа сейчас: {float(i['margin']):.1%}")
        if i.get("floor"):
            lines.append(f"Пол (мин. маржа): {i['floor']} ₽")
        lines.append(f"Стратегия: {i.get('strategy', '—')}")
        if i.get("new"):
            lines.append(f"Решение: {i['new']} ₽ ({i.get('status')})")
        if i.get("reason"):
            lines.append(f"Почему: {i['reason'][:300]}")
        for a in i.get("alerts", [])[:3]:
            lines.append(f"⚠️ {a}")
    else:
        lines.append("Товар не под управлением (нет активной строки в «Стратегии»)")
    if c.changes:
        lines.append("Последние изменения:")
        for ch in c.changes:
            lines.append(
                f"• {aware(ch.ts).astimezone(MSK):%d.%m %H:%M} {ch.old_price}→{ch.new_price} "
                f"{STATUS_RU.get(ch.status, ch.status)}"
            )
    return "\n".join(lines)


def report_text(changes: list[PriceChange], names: dict[str, str], below_floor: int, title: str) -> str:
    cnt = Counter(c.status for c in changes)
    lines = [f"📄 {title}"]
    if not changes:
        lines.append("Изменений не было")
    else:
        lines.append(", ".join(f"{STATUS_RU.get(k, k)}: {v}" for k, v in cnt.most_common()))
        moved = [c for c in changes if c.status in (ChangeStatus.APPLIED, ChangeStatus.DRY_RUN)]
        ups = sum(1 for c in moved if c.new_price > c.old_price)
        if moved:
            lines.append(f"Вверх: {ups}, вниз: {len(moved) - ups}")
        for c in moved[-10:]:
            lines.append(f"• {c.offer_id} {names.get(c.offer_id, '')[:25]}: {c.old_price}→{c.new_price}")
        errs = [c for c in changes if c.status == ChangeStatus.ERROR]
        for c in errs[:5]:
            lines.append(f"❌ {c.offer_id}: {(c.error or '')[:80]}")
    if below_floor:
        lines.append(f"Ниже пола маржи: {below_floor} товаров")
    return "\n".join(lines)
