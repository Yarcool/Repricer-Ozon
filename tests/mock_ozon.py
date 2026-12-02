"""In-memory fake of the Ozon Seller API (shapes follow swagger 2026-12). Used by all tests."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx


def price_item(
    offer_id: str,
    product_id: int,
    price: float,
    old_price: float = 0,
    min_price: float = 0,
    msp: float | None = None,
    sales_pct: float = 20.0,
    competitor_min: float = 0,
    auto_action=False,
):
    return {
        "offer_id": offer_id,
        "product_id": product_id,
        "acquiring": round(price * 0.015, 2),
        "price": {
            "price": price,
            "old_price": old_price,
            "min_price": min_price,
            "marketing_seller_price": msp if msp is not None else price,
            "auto_action_enabled": auto_action,
            "currency_code": "RUB",
            "vat": 0,
        },
        "commissions": {
            "sales_percent_fbo": sales_pct,
            "sales_percent_fbs": sales_pct + 2,
            "fbo_deliv_to_customer_amount": 25,
            "fbo_direct_flow_trans_min_amount": 30,
            "fbo_direct_flow_trans_max_amount": 60,
            "fbo_return_flow_amount": 50,
            "fbs_deliv_to_customer_amount": 25,
            "fbs_direct_flow_trans_min_amount": 50,
            "fbs_direct_flow_trans_max_amount": 90,
            "fbs_first_mile_min_amount": 0,
            "fbs_first_mile_max_amount": 25,
            "fbs_return_flow_amount": 60,
        },
        "price_indexes": {
            "color_index": "GREEN",
            "ozon_index_data": {
                "min_price": competitor_min,
                "min_price_in_seller": competitor_min,
                "price_index_value": 0,
            },
            "external_index_data": {},
            "competitor_index_data": {},
            "self_marketplaces_index_data": {},
        },
        "marketing_actions": {"actions": [], "ozon_actions_exist": False},
        "volume_weight": 0.5,
    }


class FakeOzon:
    def __init__(self):
        self.products: dict[str, dict] = {}
        self.stocks: dict[str, list[dict]] = {}
        self.sales: list[dict] = []
        self.actions: list[dict] = []
        self.action_products: dict[int, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.imports: list[dict] = []
        self.fail_next: list[httpx.Response] = []
        self.page_size_override: int | None = None
        self.reject_offers: dict[str, str] = {}

    def add(self, offer_id: str, product_id: int, price: float, sku: int | None = None, fbo=10, fbs=0, **kw):
        self.products[offer_id] = {
            "sku": sku or product_id + 1_000_000,
            **price_item(offer_id, product_id, price, **kw),
        }
        self.stocks[offer_id] = [
            {"type": "fbo", "present": fbo, "reserved": 0, "sku": sku},
            {"type": "fbs", "present": fbs, "reserved": 0, "sku": sku},
        ]

    # --- transport -----------------------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        self.calls.append((req.url.path, body))
        if self.fail_next:
            return self.fail_next.pop(0)
        fn = {
            "/v3/product/list": self._list,
            "/v3/product/info/list": self._info,
            "/v5/product/info/prices": self._prices,
            "/v1/product/import/prices": self._import,
            "/v4/product/info/stocks": self._stocks,
            "/v1/analytics/data": self._analytics,
            "/v1/actions": self._actions,
            "/v2/actions/products": self._action_products,
            "/v2/actions/products/deactivate": self._deactivate,
        }.get(req.url.path)
        if not fn:
            return httpx.Response(404, json={"code": 5, "message": "not found"})
        return fn(body)

    def _page(self, keys: list[str], cursor: str, limit: int):
        size = self.page_size_override or limit
        start = int(cursor or 0)
        chunk = keys[start : start + size]
        nxt = str(start + size) if start + size < len(keys) else ""
        return chunk, nxt

    def _filter(self, body):
        wanted = body.get("filter", {}).get("offer_id")
        return [k for k in self.products if not wanted or k in wanted]

    def _list(self, b):
        chunk, nxt = self._page(list(self.products), b.get("last_id", ""), b.get("limit", 1000))
        items = [
            {
                "offer_id": k,
                "product_id": self.products[k]["product_id"],
                "sku": self.products[k]["sku"],
                "archived": False,
                "has_fbo_stocks": True,
                "has_fbs_stocks": False,
            }
            for k in chunk
        ]
        return httpx.Response(
            200, json={"result": {"items": items, "last_id": nxt, "total_items": len(self.products)}}
        )

    def _info(self, b):
        items = [
            {
                "id": self.products[k]["product_id"],
                "offer_id": k,
                "sku": self.products[k]["sku"],
                "name": f"Товар {k}",
            }
            for k in b.get("offer_id", [])
            if k in self.products
        ]
        return httpx.Response(200, json={"items": items})

    def _prices(self, b):
        chunk, nxt = self._page(self._filter(b), b.get("cursor", ""), b.get("limit", 1000))
        items = [{k: v for k, v in self.products[o].items() if k != "sku"} for o in chunk]
        return httpx.Response(200, json={"items": items, "cursor": nxt, "total_items": len(chunk)})

    def _import(self, b):
        res = []
        assert len(b["prices"]) <= 1000
        for p in b["prices"]:
            self.imports.append(p)
            oid = p["offer_id"]
            if oid in self.reject_offers or oid not in self.products:
                res.append(
                    {
                        "offer_id": oid,
                        "updated": False,
                        "errors": [{"code": self.reject_offers.get(oid, "NOT_FOUND"), "message": "rejected"}],
                    }
                )
                continue
            pr = self.products[oid]["price"]
            pr["price"] = float(Decimal(p["price"]))
            pr["marketing_seller_price"] = pr["price"]
            if "old_price" in p:
                pr["old_price"] = float(Decimal(p["old_price"]))
            if "min_price" in p:
                pr["min_price"] = float(Decimal(p["min_price"]))
            if p.get("auto_action_enabled") in ("ENABLED", "DISABLED"):
                pr["auto_action_enabled"] = p["auto_action_enabled"] == "ENABLED"
            res.append(
                {
                    "offer_id": oid,
                    "product_id": self.products[oid]["product_id"],
                    "updated": True,
                    "errors": [],
                }
            )
        return httpx.Response(200, json={"result": res})

    def _stocks(self, b):
        chunk, nxt = self._page(self._filter(b), b.get("cursor", ""), b.get("limit", 1000))
        items = [
            {"offer_id": o, "product_id": self.products[o]["product_id"], "stocks": self.stocks.get(o, [])}
            for o in chunk
        ]
        return httpx.Response(200, json={"items": items, "cursor": nxt, "total_items": len(chunk)})

    def _analytics(self, b):
        off, lim = b.get("offset", 0), b.get("limit", 1000)
        page = self.sales[off : off + lim]
        return httpx.Response(200, json={"result": {"data": page, "totals": []}, "timestamp": "x"})

    def _actions(self, b):
        return httpx.Response(200, json={"result": self.actions})

    def _action_products(self, b):
        return httpx.Response(
            200, json={"products": self.action_products.get(b["action_id"], []), "last_id": ""}
        )

    def _deactivate(self, b):
        return httpx.Response(200, json={"product_ids": b["product_ids"]})
