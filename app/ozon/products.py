from __future__ import annotations

from app.ozon.client import OzonClient
from app.ozon.models import ProductRef


async def list_products(client: OzonClient, include_archived: bool = False) -> list[ProductRef]:
    """All products via /v3/product/list, paged by last_id."""
    refs: list[ProductRef] = []
    last_id = ""
    while True:
        data = await client.post(
            "/v3/product/list", {"filter": {"visibility": "ALL"}, "last_id": last_id, "limit": 1000}
        )
        res = data.get("result", {})
        items = res.get("items", [])
        for it in items:
            if it.get("archived") and not include_archived:
                continue
            refs.append(ProductRef.model_validate(it))
        last_id = res.get("last_id") or ""
        if not items or not last_id:
            break
    return refs


async def product_names(client: OzonClient, offer_ids: list[str]) -> dict[str, dict]:
    """offer_id -> {"name", "sku", "product_id"} via /v3/product/info/list (<=1000 per call)."""
    out: dict[str, dict] = {}
    for i in range(0, len(offer_ids), 1000):
        data = await client.post("/v3/product/info/list", {"offer_id": offer_ids[i : i + 1000]})
        for it in data.get("items", []):
            out[it["offer_id"]] = {
                "name": it.get("name", ""),
                "sku": it.get("sku"),
                "product_id": it.get("id"),
            }
    return out
