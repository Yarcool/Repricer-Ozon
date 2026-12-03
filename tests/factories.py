from datetime import datetime
from decimal import Decimal as D

from app.config import MSK
from app.engine.economics import Scheme, TaxMode
from app.engine.unit_inputs import build_unit
from app.ozon.analytics import SalesMetrics
from app.ozon.models import PriceInfo, StockInfo
from app.sheets.reader import GlobalSettings, MarginRow, StrategyRow
from app.sheets.schema import StrategyName
from app.strategies.base import ProductContext

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=MSK)  # Thursday


def price_info(price=3000, msp=None, old=0, k=39, trunk=200, competitor=None, self_mp=None, auto_action=False):
    return PriceInfo.model_validate({
        "offer_id": "066773", "product_id": 1,
        "price": {"price": price, "old_price": old, "marketing_seller_price": msp or price,
                  "auto_action_enabled": auto_action},
        "commissions": {"sales_percent_fbo": k, "sales_percent_fbs": k + 4,
                        "fbo_direct_flow_trans_max_amount": trunk, "fbo_deliv_to_customer_amount": 25,
                        "fbs_first_mile_max_amount": 30, "fbs_direct_flow_trans_max_amount": 80,
                        "fbs_deliv_to_customer_amount": 25},
        "price_indexes": {"ozon_index_data": {"min_price_in_seller": competitor or 0},
                          "self_marketplaces_index_data": {"min_price_in_seller": self_mp or 0}},
    })


def margin_row(cost=540, min_margin=None, target=None, drr=D(0), scheme=Scheme.BOTH):
    return MarginRow(row=1, offer_id="066773", sku=1, name="Крем", cost=D(cost) if cost is not None else None,
                     packaging=D(0), inbound=D(0), other=D(0), tax=TaxMode.USN15, scheme=scheme,
                     target_margin=target, min_margin=min_margin, drr=drr)


def ctx(strategy=StrategyName.MARGIN, pi=None, mr="default", settings=None, stock=50, sales=(7, 14, 30),
        now=NOW, **row_kw) -> ProductContext:
    gs = settings or GlobalSettings()
    pi = pi or price_info()
    mr = margin_row() if mr == "default" else mr
    unit = build_unit(mr, pi, gs) if mr else None
    row = StrategyRow(offer_id="066773", active=True, strategy=strategy, **row_kw)
    return ProductContext(
        offer_id="066773", now=now, price=pi, strategy=row, settings=gs, margin_row=mr, unit=unit,
        stock=StockInfo(offer_id="066773", product_id=1, fbo_present=stock) if stock is not None else None,
        sales=SalesMetrics(sales_7d=D(sales[0]), sales_14d=D(sales[1]), sales_30d=D(sales[2])) if sales else None,
    )
