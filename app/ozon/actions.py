"""Ozon promotions. API can remove products only from 'Промокоды' (voucher) actions;
other actions are prevented by disabling auto-actions and setting min_price."""

from __future__ import annotations

from app.ozon.client import OzonClient
from app.ozon.models import Action, ActionProduct, _dec


async def list_actions(client: OzonClient) -> list[Action]:
    data = await client.get("/v1/actions")
    return [Action.model_validate(a) for a in data.get("result", [])]


async def action_products(client: OzonClient, action_id: int) -> list[ActionProduct]:
    out: list[ActionProduct] = []
    last_id = ""
    while True:
        data = await client.post(
            "/v2/actions/products", {"action_id": action_id, "limit": 1000, "last_id": last_id}
        )
        prods = data.get("products", [])
        for p in prods:
            ap = ActionProduct.model_validate(p)
            ap.website_price = _dec((p.get("website_prices") or {}).get("price"))
            out.append(ap)
        last_id = data.get("last_id") or ""
        if not prods or not last_id:
            break
    return out


async def deactivate_voucher(client: OzonClient, action_id: int, product_ids: list[int]) -> list[str]:
    data = await client.post(
        "/v2/actions/products/deactivate",
        {"action_id": action_id, "product_ids": [str(p) for p in product_ids]},
    )
    return data.get("product_ids", [])
