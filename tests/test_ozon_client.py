from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.ozon import actions, analytics, prices, products, stocks
from app.ozon.client import OzonClient, OzonError, TokenBucket
from app.ozon.models import PriceUpdate
from tests.mock_ozon import FakeOzon

SECRET = "very-secret-api-key"


def make(fake: FakeOzon, **kw) -> OzonClient:
    return OzonClient("12345", SECRET, rps=1000, backoff_base=0.001, transport=fake.transport(), **kw)


@pytest.fixture
def fake():
    f = FakeOzon()
    for i in range(5):
        f.add(f"0{i}1264", 100 + i, 1000 + i * 100)
    return f


async def test_list_products_paginates(fake):
    fake.page_size_override = 2
    async with make(fake) as c:
        refs = await products.list_products(c)
    assert [r.offer_id for r in refs] == list(fake.products)
    assert refs[0].offer_id.startswith("0")  # leading zeros preserved
    assert sum(1 for p, _ in fake.calls if p == "/v3/product/list") == 3


async def test_fetch_prices_parses_and_paginates(fake):
    fake.page_size_override = 2
    async with make(fake) as c:
        res = await prices.fetch_prices(c, list(fake.products))
    assert len(res) == 5
    pi = res["001264"]
    assert pi.price.price == Decimal("1000")
    assert pi.commissions.sales_percent_fbo == Decimal("20")
    assert pi.price.old_price == Decimal(0) or pi.price.old_price is None or pi.price.old_price == 0


async def test_zero_index_is_none(fake):
    async with make(fake) as c:
        res = await prices.fetch_prices(c, ["001264"])
    assert res["001264"].price_indexes.ozon_index_data.min_price is None


async def test_import_batches_over_1000(fake):
    ups = [PriceUpdate(offer_id=f"x{i}", price=Decimal(100)) for i in range(2500)]
    async with make(fake) as c:
        res = await prices.import_prices(c, ups)
    assert len(res) == 2500
    assert sum(1 for p, _ in fake.calls if p == "/v1/product/import/prices") == 3


async def test_import_payload_format(fake):
    up = PriceUpdate(
        offer_id="001264",
        price=Decimal("1190"),
        old_price=Decimal("1490"),
        min_price=Decimal("990.5"),
        auto_action_enabled="DISABLED",
    )
    async with make(fake) as c:
        res = await prices.import_prices(c, [up])
    sent = fake.imports[-1]
    assert sent["price"] == "1190.00" and sent["old_price"] == "1490.00" and sent["min_price"] == "990.50"
    assert sent["auto_action_enabled"] == "DISABLED" and "product_id" not in sent
    assert res[0].updated


async def test_retry_on_429_then_success(fake):
    fake.fail_next = [
        httpx.Response(429, headers={"Retry-After": "0"}, json={"code": 8, "message": "rate"}),
        httpx.Response(503, json={}),
    ]
    async with make(fake) as c:
        res = await prices.fetch_prices(c, ["001264"])
    assert "001264" in res


async def test_gives_up_after_retries(fake):
    fake.fail_next = [httpx.Response(500, json={"message": "boom"})] * 10
    async with make(fake, max_retries=2) as c:
        with pytest.raises(OzonError) as e:
            await prices.fetch_prices(c, ["001264"])
    assert e.value.status == 500


async def test_400_not_retried_and_no_secret_in_error(fake):
    fake.fail_next = [httpx.Response(400, json={"code": 3, "message": "invalid"})]
    async with make(fake) as c:
        with pytest.raises(OzonError) as e:
            await prices.fetch_prices(c, ["001264"])
    assert len(fake.calls) == 1 and SECRET not in str(e.value)


async def test_stocks_aggregate(fake):
    fake.stocks["001264"] = [
        {"type": "fbo", "present": 7, "reserved": 2},
        {"type": "fbs", "present": 3, "reserved": 0},
        {"type": "rfbs", "present": 1, "reserved": 1},
    ]
    async with make(fake) as c:
        res = await stocks.fetch_stocks(c, ["001264"])
    s = res["001264"]
    assert (s.fbo_present, s.fbs_present, s.available) == (7, 4, 8)


async def test_analytics_aggregate(fake):
    today = date(2026, 12, 2)
    fake.sales = [
        {"dimensions": [{"id": "111"}, {"id": "2026-12-02"}], "metrics": [2, 2000, 1, 0]},
        {"dimensions": [{"id": "111"}, {"id": "2026-11-27"}], "metrics": [3, 3000, 3, 0]},
        {"dimensions": [{"id": "111"}, {"id": "2026-11-20"}], "metrics": [5, 5000, 5, 1]},
    ]
    async with make(fake) as c:
        rows = await analytics.fetch_sales(c, *analytics.window(today))
    m = analytics.aggregate(rows, today)[111]
    assert (m.sales_7d, m.sales_14d, m.sales_30d) == (5, 10, 10)


async def test_actions(fake):
    fake.actions = [{"id": 7, "title": "Промокод", "is_voucher_action": True, "is_participating": True}]
    fake.action_products[7] = [
        {
            "id": 100,
            "price": {"amount": "1000"},
            "action_price": {"amount": "900"},
            "website_prices": {"price": {"amount": "880", "currency": "RUB"}},
        }
    ]
    async with make(fake) as c:
        acts = await actions.list_actions(c)
        prods = await actions.action_products(c, acts[0].id)
        removed = await actions.deactivate_voucher(c, 7, [100])
    assert prods[0].action_price == Decimal(900) and prods[0].website_price == Decimal(880)
    assert removed == ["100"]


async def test_token_bucket_limits_rate():
    import time

    tb = TokenBucket(rate=20)
    t0 = time.monotonic()
    for _ in range(30):
        await tb.acquire()
    assert time.monotonic() - t0 >= 0.45  # 20 burst + 10 at 20/s
