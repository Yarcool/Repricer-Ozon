"""Sales metrics via /v1/analytics/data (1 req/min, enforced by client). Premium Plus: no period limit."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from pydantic import BaseModel

from app.ozon.client import OzonClient
from app.ozon.models import SalesRow

METRICS = ["ordered_units", "revenue", "delivered_units", "returns"]


async def fetch_sales(client: OzonClient, date_from: date, date_to: date) -> list[SalesRow]:
    rows: list[SalesRow] = []
    offset = 0
    while True:
        data = await client.post(
            "/v1/analytics/data",
            {
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "dimension": ["sku", "day"],
                "metrics": METRICS,
                "limit": 1000,
                "offset": offset,
            },
        )
        page = data.get("result", {}).get("data", [])
        for r in page:
            dims, m = r.get("dimensions", []), r.get("metrics", [])
            vals = dict(zip(METRICS, (Decimal(str(x)) for x in m), strict=False))
            rows.append(SalesRow(sku=int(dims[0]["id"]), day=dims[1]["id"], **vals))
        if len(page) < 1000:
            break
        offset += 1000
    return rows


class SalesMetrics(BaseModel):
    sales_7d: Decimal = Decimal(0)
    sales_14d: Decimal = Decimal(0)
    sales_30d: Decimal = Decimal(0)
    revenue_30d: Decimal = Decimal(0)

    @property
    def avg_daily_30d(self) -> Decimal:
        return self.sales_30d / 30


def aggregate(rows: list[SalesRow], today: date) -> dict[int, SalesMetrics]:
    out: dict[int, SalesMetrics] = defaultdict(SalesMetrics)
    for r in rows:
        age = (today - date.fromisoformat(r.day)).days
        m = out[r.sku]
        if age < 30:
            m.sales_30d += r.ordered_units
            m.revenue_30d += r.revenue
        if age < 14:
            m.sales_14d += r.ordered_units
        if age < 7:
            m.sales_7d += r.ordered_units
    return dict(out)


def window(today: date, days: int = 30) -> tuple[date, date]:
    return today - timedelta(days=days - 1), today
