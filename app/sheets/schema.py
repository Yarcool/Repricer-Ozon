"""Google Sheet layout: one place that defines sheets, columns, dropdowns and checkboxes.

template.py builds the spreadsheet from this, reader.py parses it by header name
(column order may change, header text must not).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.engine.economics import Scheme, TaxMode


class Kind(StrEnum):
    TEXT = "text"
    NUM = "num"  # rubles / plain number
    PCT = "pct"  # percent; stored as fraction (0.2), shown as 20%
    BOOL = "bool"  # checkbox
    ENUM = "enum"  # dropdown
    FORMULA = "formula"
    TIME = "time"


@dataclass(frozen=True)
class Col:
    key: str
    header: str
    kind: Kind = Kind.TEXT
    options: tuple[str, ...] = ()
    hidden: bool = False
    width: int = 120
    note: str = ""


@dataclass(frozen=True)
class SheetSpec:
    title: str
    cols: tuple[Col, ...]
    frozen_rows: int = 1
    protected: bool = False  # only the bot writes
    tab_color: tuple[float, float, float] = (0.6, 0.6, 0.6)
    extra: dict = field(default_factory=dict)

    def col_index(self, key: str) -> int:
        return next(i for i, c in enumerate(self.cols) if c.key == key)


class StrategyName(StrEnum):
    MRC = "МРЦ"
    MARGIN = "Маржинальность"
    CROSS = "Кросс-цена"
    RULES = "Правила"
    SCHEDULE = "Карта цен"
    COMPETITORS = "Конкуренты"


class RuleCondition(StrEnum):
    STOCK_LT = "остаток <"
    STOCK_GT = "остаток >"
    DAYS_OF_STOCK_LT = "дней запаса <"
    SALES7_LT = "продаж за 7 дней <"
    SALES7_GT = "продаж за 7 дней >"
    WEEKDAY = "день недели"
    TURNOVER_GT = "оборачиваемость >"


class RuleAction(StrEnum):
    PLUS_PCT = "+%"
    MINUS_PCT = "-%"
    PLUS_RUB = "+руб"
    MINUS_RUB = "-руб"
    SET = "установить цену"


class CompetitorMode(StrEnum):
    BELOW = "дешевле минимального на"
    EQUAL = "равно минимальному"
    ABOVE = "дороже на"


class StepUnit(StrEnum):
    RUB = "руб"
    PCT = "%"


class CrossSource(StrEnum):
    MANUAL = "вручную"
    PRICE_INDEX = "price_indexes (свои цены на др. площадках)"
    WB = "WB"
    YM = "ЯМ"
    AVITO = "Авито"


class Mode(StrEnum):
    DRY_RUN = "dry-run"
    LIVE = "боевой"


class LogStatus(StrEnum):
    APPLIED = "применено"
    DRY_RUN = "dry-run"
    BLOCKED = "заблокировано предохранителем"
    ERROR = "ошибка Ozon"
    PENDING = "ждёт подтверждения"
    REJECTED = "отклонено"


def _opts(e) -> tuple[str, ...]:
    return tuple(x.value for x in e)


MARGIN = SheetSpec(
    "Маржа",
    (
        Col("offer_id", "offer_id", width=110),
        Col("sku", "sku", Kind.NUM, width=100),
        Col("name", "Название", width=260),
        Col("cost", "Себестоимость, ₽", Kind.NUM),
        Col("packaging", "Упаковка, ₽", Kind.NUM),
        Col("inbound", "Доставка до склада, ₽", Kind.NUM),
        Col("other", "Прочие расходы на ед., ₽", Kind.NUM),
        Col("storage", "Хранение, ₽ на ед.", Kind.NUM),
        Col("drr", "ДРР, %", Kind.PCT, note="Доля рекламных расходов от выручки. Пусто = из «Настроек»"),
        Col("buyout", "% выкупа", Kind.PCT, note="Пусто = считается по продажам из аналитики Ozon"),
        Col("tax", "Налог", Kind.ENUM, _opts(TaxMode), width=150),
        Col("scheme", "Схема", Kind.ENUM, _opts(Scheme), width=80),
        Col("target_margin", "Целевая маржа, %", Kind.PCT),
        Col("min_margin", "Мин. маржа, %", Kind.PCT),
        Col("min_price", "Мин. цена (расчёт)", Kind.FORMULA, width=130),
        Col("target_price", "Целевая цена (расчёт)", Kind.FORMULA, width=130),
        Col("current_price", "Цена сейчас", Kind.NUM, note="Пишет бот"),
        Col("current_margin", "Маржа сейчас, %", Kind.PCT, note="Пишет бот"),
        Col("role", "Роль", width=100),
        Col("abc", "ABC", width=50),
        # service columns written by the engine from Ozon API (hidden)
        Col("k_fbo", "svc: комиссия FBO", Kind.PCT, hidden=True),
        Col("k_fbs", "svc: комиссия FBS", Kind.PCT, hidden=True),
        Col("l_fbo", "svc: ₽ на ед. FBO (логистика+миля+возвраты+хранение)", Kind.NUM, hidden=True),
        Col("l_fbs", "svc: ₽ на ед. FBS (обработка+логистика+миля+возвраты+хранение)", Kind.NUM, hidden=True),
        Col("rate", "svc: % от цены (эквайринг+упаковка+потери+реклама)", Kind.PCT, hidden=True),
        Col("svc_updated", "svc: обновлено", hidden=True),
    ),
    tab_color=(0.2, 0.6, 0.3),
)

STRATEGIES = SheetSpec(
    "Стратегии",
    (
        Col("offer_id", "offer_id", width=110),
        Col("active", "Активна", Kind.BOOL, width=70),
        Col("strategy", "Стратегия", Kind.ENUM, _opts(StrategyName), width=140),
        Col(
            "mrc",
            "МРЦ, ₽",
            Kind.NUM,
            note="МРЦ поставщика: цена на сайте не ниже. Действует при любой стратегии",
        ),
        Col("cross_group", "Группа кросс-цены", width=120),
        Col("rules_on_top", "Правила поверх", Kind.BOOL, width=90),
        Col("schedule_on_top", "Карта цен поверх", Kind.BOOL, width=90),
        Col("floor", "Пол цены, ₽", Kind.NUM, note="Ручной, опционально. Пол по марже действует всегда"),
        Col("ceiling", "Потолок цены, ₽", Kind.NUM),
        Col("max_step", "Макс. шаг за раз, %", Kind.PCT, note="Пусто = из «Настроек»"),
        Col("old_price_pct", "Зачёркнутая, % к цене", Kind.PCT, note="Пусто = не трогать old_price"),
        Col("comment", "Комментарий", width=220),
    ),
    tab_color=(0.2, 0.4, 0.8),
)

RULES = SheetSpec(
    "Правила",
    (
        Col("id", "id", width=50),
        Col("target", "offer_id или группа", width=130),
        Col("condition", "Условие", Kind.ENUM, _opts(RuleCondition), width=160),
        Col("value", "Значение", width=100, note="Для «день недели»: пн,вт,…"),
        Col("action", "Действие", Kind.ENUM, _opts(RuleAction), width=130),
        Col("action_value", "Значение действия", Kind.NUM),
        Col("priority", "Приоритет", Kind.NUM, width=80, note="Меньше = раньше"),
        Col("active", "Активно", Kind.BOOL, width=70),
    ),
    tab_color=(0.8, 0.5, 0.1),
)

SCHEDULE = SheetSpec(
    "Карта цен",
    (
        Col("offer_id", "offer_id", width=110),
        Col("days", "Дата / дни недели", width=150, note="2026-12-31, или пн,ср,пт, или ежедневно"),
        Col("time_from", "Время с", Kind.TIME, width=80),
        Col("time_to", "Время до", Kind.TIME, width=80),
        Col("value", "Цена или % к базовой", width=140, note="1490 или -10%"),
        Col("active", "Активно", Kind.BOOL, width=70),
    ),
    tab_color=(0.6, 0.3, 0.7),
)

COMPETITORS = SheetSpec(
    "Конкуренты",
    (
        Col("offer_id", "offer_id", width=110),
        Col("mode", "Режим", Kind.ENUM, _opts(CompetitorMode), width=180),
        Col("step", "Шаг", Kind.NUM, width=70),
        Col("unit", "Ед.", Kind.ENUM, _opts(StepUnit), width=60),
        Col("active", "Активно", Kind.BOOL, width=70),
    ),
    tab_color=(0.8, 0.2, 0.2),
    extra={"note": "Источник: мин. цена аналогов на Ozon из price_indexes. Отдельные SKU — позже."},
)

CROSS = SheetSpec(
    "Кросс-цены",
    (
        Col("group", "Группа", width=120),
        Col("offer_id", "offer_id", width=110),
        Col("reference", "Эталонная цена, ₽", Kind.NUM),
        Col("source", "Источник эталона", Kind.ENUM, _opts(CrossSource), width=220),
        Col("tolerance", "Допуск, %", Kind.PCT),
        Col("active", "Активно", Kind.BOOL, width=70),
    ),
    tab_color=(0.1, 0.6, 0.7),
)

LOG = SheetSpec(
    "Лог",
    (
        Col("ts", "Дата-время (МСК)", width=150),
        Col("offer_id", "offer_id", width=110),
        Col("strategy", "Стратегия", width=120),
        Col("old_price", "Старая цена", Kind.NUM),
        Col("new_price", "Новая цена", Kind.NUM),
        Col("buyer_price", "Цена покупателя", Kind.NUM),
        Col("margin", "Маржа после, %", Kind.PCT),
        Col("reason", "Причина", width=380),
        Col("status", "Статус", width=200),
    ),
    protected=True,
    tab_color=(0.4, 0.4, 0.4),
)


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    default: str
    kind: Kind = Kind.TEXT
    options: tuple[str, ...] = ()
    note: str = ""


SETTINGS_ITEMS: tuple[Setting, ...] = (
    Setting("mode", "Режим", Mode.DRY_RUN.value, Kind.ENUM, _opts(Mode)),
    Setting("enabled", "Работа разрешена (глобальный выключатель)", "TRUE", Kind.BOOL),
    Setting("interval_min", "Интервал цикла, мин", "10", Kind.NUM),
    Setting("tg_chat_id", "Telegram chat_id для уведомлений", ""),
    Setting("default_tax", "Налог по умолчанию", TaxMode.USN15.value, Kind.ENUM, _opts(TaxMode)),
    Setting("default_scheme", "Схема по умолчанию", Scheme.BOTH.value, Kind.ENUM, _opts(Scheme)),
    Setting("max_step", "Макс. шаг за цикл, %", "0.05", Kind.PCT),
    Setting("daily_limit", "Макс. изменение за сутки, %", "0.15", Kind.PCT),
    Setting("anomaly", "Аномалия: отличие от вчера больше, %", "0.30", Kind.PCT),
    Setting("min_delta_rub", "Не менять, если разница меньше, ₽", "1", Kind.NUM),
    Setting("min_delta_pct", "Не менять, если разница меньше, %", "0.005", Kind.PCT),
    Setting("acquiring_pct", "Эквайринг, % от цены", "0.013", Kind.PCT),
    Setting("packaging_pct", "Упаковка и прочие затраты, % от цены", "0.02", Kind.PCT),
    Setting("losses_pct", "Потери, % от цены", "0.05", Kind.PCT),
    Setting("returns_pct", "Возвраты/отмены, % от логистики", "0.12", Kind.PCT),
    Setting("default_drr", "ДРР по умолчанию, %", "0", Kind.PCT, note="Если у товара ДРР не заполнена"),
    Setting(
        "default_buyout",
        "% выкупа по умолчанию",
        "1",
        Kind.PCT,
        note="Если нет ни ручного значения, ни данных Ozon. Реклама на ед. = цена × ДРР / выкуп",
    ),
    Setting(
        "default_min_margin",
        "Мин. маржа по умолчанию, %",
        "0.08",
        Kind.PCT,
        note="Если в «Маржа» не заполнена. Пол цены считается по ней",
    ),
    Setting(
        "default_target_margin",
        "Целевая маржа по умолчанию, %",
        "",
        Kind.PCT,
        note="Пусто = «Маржинальность» только держит пол, цену вверх не тянет",
    ),
    Setting(
        "mrc_disable_auto_actions", "Для товаров с МРЦ выключать автоприменение акций", "TRUE", Kind.BOOL
    ),
    Setting(
        "floor_raise_mode", "Если цена ниже пола маржи", "постепенно", Kind.ENUM, ("постепенно", "сразу")
    ),
    Setting("floor_raise_daily_pct", "Подъём к полу: не больше, % в сутки", "0.01", Kind.PCT),
    Setting(
        "no_raise_drr_below",
        "Не поднимать к полу, если ДРР товара меньше, %",
        "0.05",
        Kind.PCT,
        note="Пустая ДРР = рекламы нет = не поднимаем",
    ),
    Setting("set_min_price", "Ставить мин. цену по марже в min_price Ozon", "TRUE", Kind.BOOL),
    Setting(
        "old_price_lt400_rub",
        "old_price: при цене < 400 ₽ разница не меньше, ₽",
        "20",
        Kind.NUM,
        note="Сверить с Базой знаний Ozon",
    ),
    Setting("old_price_mid_pct", "old_price: при цене 400–10 000 ₽ разница не меньше, %", "0.05", Kind.PCT),
    Setting("old_price_gt10k_rub", "old_price: при цене > 10 000 ₽ разница не меньше, ₽", "500", Kind.NUM),
    Setting(
        "competitor_index",
        "Конкуренты: какой индекс брать",
        "ozon_index_data",
        Kind.ENUM,
        ("ozon_index_data", "competitor_index_data", "external_index_data"),
    ),
)

SETTINGS = SheetSpec(
    "Настройки",
    (
        Col("key", "key", hidden=True),
        Col("label", "Параметр", width=380),
        Col("value", "Значение", width=200),
        Col("note", "Примечание", width=260),
    ),
    tab_color=(0.3, 0.3, 0.3),
)

ALL_SHEETS: tuple[SheetSpec, ...] = (MARGIN, STRATEGIES, RULES, SCHEDULE, COMPETITORS, CROSS, LOG, SETTINGS)
