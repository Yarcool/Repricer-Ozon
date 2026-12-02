from __future__ import annotations

from app.ozon.client import OzonClient
from app.ozon.models import StockInfo


async def fetch_stocks(client: OzonClient, offer_ids: list[str]) -> dict[str, StockInfo]:
    out: dict[str, StockInfo] = {}
    for i in range(0, len(offer_ids), 1000):
        cursor = ""
        while True:
            body = {"filter": {"offer_id": offer_ids[i : i + 1000], "visibility": "ALL"}, "limit": 1000}
            if cursor:
                body["cursor"] = cursor
            data = await client.post("/v4/product/info/stocks", body)
            items = data.get("items", [])
            for it in items:
                s = StockInfo(offer_id=it["offer_id"], product_id=it["product_id"])
                for st in it.get("stocks", []):
                    t = st.get("type")
                    if t == "fbo":
                        s.fbo_present += st.get("present", 0)
                        s.fbo_reserved += st.get("reserved", 0)
                    elif t in ("fbs", "rfbs"):
                        s.fbs_present += st.get("present", 0)
                        s.fbs_reserved += st.get("reserved", 0)
                out[s.offer_id] = s
            cursor = data.get("cursor") or ""
            if not items or not cursor:
                break
    return out
