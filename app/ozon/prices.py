from __future__ import annotations

import logging

from app.ozon.client import OzonClient
from app.ozon.models import ImportResult, PriceInfo, PriceUpdate

log = logging.getLogger(__name__)
BATCH = 1000


async def fetch_prices(client: OzonClient, offer_ids: list[str]) -> dict[str, PriceInfo]:
    out: dict[str, PriceInfo] = {}
    for i in range(0, len(offer_ids), BATCH):
        cursor = ""
        while True:
            body = {"filter": {"offer_id": offer_ids[i : i + BATCH], "visibility": "ALL"}, "limit": BATCH}
            if cursor:
                body["cursor"] = cursor
            data = await client.post("/v5/product/info/prices", body)
            items = data.get("items", [])
            for it in items:
                try:
                    pi = PriceInfo.model_validate(it)
                except Exception as e:  # one malformed item must not kill the cycle
                    log.error("Bad price item %s: %s", it.get("offer_id"), e)
                    continue
                out[pi.offer_id] = pi
            cursor = data.get("cursor") or ""
            if not items or not cursor:
                break
    return out


async def import_prices(client: OzonClient, updates: list[PriceUpdate]) -> list[ImportResult]:
    results: list[ImportResult] = []
    for i in range(0, len(updates), BATCH):
        batch = updates[i : i + BATCH]
        data = await client.post("/v1/product/import/prices", {"prices": [u.to_api() for u in batch]})
        for r in data.get("result", []):
            results.append(ImportResult.model_validate(r))
    return results
