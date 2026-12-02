# Ozon Seller API — сверка (этап 0)

Источник: `https://docs.ozon.ru/api/seller/swagger.json` (спецификация, из которой собирается docs.ozon.ru), скачано 2026-12-02, 500 методов.

## Методы, которые использует репрайсер

| Задача | Метод | Ключевые факты из спеки |
|---|---|---|
| Список товаров | `POST /v3/product/list` | `limit` ≤ 1000, пагинация `last_id`. `result.total` отключат **7.12.2026** → читаем `total_items` |
| Карточки | `POST /v3/product/info/list` | `offer_id[]` / `product_id[]` / `sku[]`; есть `name`, `sku`, `statuses`, `stocks` |
| Цены, комиссии, индексы | `POST /v5/product/info/prices` | ≤ 1000 `offer_id`; курсор `cursor`; `total` отключат 7.12.2026 |
| Обновление цен | `POST /v1/product/import/prices` | ≤ **1000** в запросе; цену товара **не чаще 10 раз в час**; `old_price=0` сбрасывает зачёркнутую; если есть `offer_id` и `product_id` — берётся `offer_id` (шлём только `offer_id`) |
| Остатки | `POST /v4/product/info/stocks` | `limit` 1…1000; `stocks[].type`: fbo/fbs/rfbs/fbp; `present`, `reserved` |
| Продажи | `POST /v1/analytics/data` | **1 запрос/мин**; ≤ 14 метрик; `limit` ≤ 1000; с Premium Plus — без ограничений по периоду |
| Акции | `GET /v1/actions` | список доступных акций, `is_participating`, `freeze_date` |
| Товары в акции | `POST /v2/actions/products` | есть `website_prices` (цена на сайте) и `action_price` |
| Вывод из акции | `POST /v2/actions/products/deactivate` | **только акция «Промокоды»**. Эластичный/Максимальный бустинг — через `/v1/actions/products/update` |
| Детальные цены | `POST /v1/product/prices/details` | `customer_price`, `discount_percent` (скидка за счёт Ozon). **Только Premium Pro** |

## Поля `/v5/product/info/prices`

- `price.price` — предельная цена без акций; `price.old_price`; `price.min_price` — нижний порог (акции, автодобавление, стратегии); `price.marketing_seller_price` — цена с акциями продавца, **без доп. скидки Ozon**; `price.auto_action_enabled`, `price.auto_add_to_ozon_actions_list_enabled`; `price.net_price`; `price.vat`.
- `commissions`: `sales_percent_fbo|fbs|rfbs|fbp`, `fbo_deliv_to_customer_amount`, `fbo_direct_flow_trans_min/max_amount`, `fbo_return_flow_amount`, `fbs_deliv_to_customer_amount`, `fbs_direct_flow_trans_min/max_amount`, `fbs_first_mile_min/max_amount`, `fbs_return_flow_amount`.
- `acquiring` — максимальная комиссия за эквайринг (руб).
- `price_indexes`: `color_index` (WITHOUT_INDEX/SUPER/GREEN/YELLOW/RED), и блоки `competitor_index_data`, `ozon_index_data`, `external_index_data`, `self_marketplaces_index_data` — в каждом `min_price`, `min_price_in_seller`, `price_index_value`.
- `marketing_actions.actions[]` — активные акции продавца; `ozon_actions_exist`.

## Поля `/v1/product/import/prices`

`offer_id`, `price`, `old_price`, `min_price`, `auto_action_enabled` (UNKNOWN/ENABLED/DISABLED), `auto_add_to_ozon_actions_list_enabled`, `price_strategy_enabled`, `min_price_for_auto_actions_enabled`, `net_price`, `vat` (0/0.05/0.07/0.1/0.2/0.22), `currency_code`, `quant_size`, `manage_elastic_boosting_through_price`. Цены — строки.
Ошибка `action_price_enabled_min_price_missing`: при включённом автоприменении акций и заданном `min_price` нужно сначала выключить автоприменение.

## Лимиты

- 50 запросов/с на все методы с одного Client-Id (если у метода не указан свой). Репрайсер держит 20 rps.
- 429 → заголовки `Retry-After` (сек), `Ratelimit-Remaining`; для лимитов по товарам `Item-Retry-After` (мин).

## НЕ подтверждено спецификацией

- Правила разницы `old_price` и `price` — в спеке только «должна быть больше `price`». Пороги (по памяти: <400 ₽ → >20 ₽; 400–10 000 ₽ → >5 %; >10 000 ₽ → >500 ₽) вынесены в настройки, проверить в Базе знаний продавца.
- Цены конкретных SKU конкурентов: метода нет. `/v1/pricing-strategy/competitors/list` отдаёт только список конкурентов для встроенных стратегий Ozon.
