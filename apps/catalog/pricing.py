"""
Расчёт НАШЕЙ цены (цена дилера + наценка).

Наценка: процент категории, если задан, иначе общий процент из PlatformSettings.
Одна и та же формула в двух вариантах:
- `client_price()` — в Python (для одного товара);
- `client_price_expression()` — выражение для БД (фильтры и сортировка каталога по нашей цене).
Округление до копеек (дирамов) по правилу ROUND_HALF_UP; ROUND() в PostgreSQL для numeric
округляет так же («от нуля»), поэтому результаты совпадают.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db.models import DecimalField, F, Value
from django.db.models.functions import Coalesce, Round

from apps.core.models import PlatformSettings

CENT = Decimal("0.01")
HUNDRED = Decimal("100")


def markup_percent_for(category) -> Decimal:
    if category is not None and category.markup_percent is not None:
        return category.markup_percent
    return PlatformSettings.load().default_markup_percent


def apply_markup(dealer_price: Decimal, markup_percent: Decimal) -> Decimal:
    value = Decimal(dealer_price) * (HUNDRED + Decimal(markup_percent)) / HUNDRED
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def client_price(dealer_price: Decimal, category) -> Decimal:
    return apply_markup(dealer_price, markup_percent_for(category))


def client_price_expression(price_field="price", category_path="product__category"):
    """Выражение «наша цена» для annotate() по модели с ценой дилера."""
    default = PlatformSettings.load().default_markup_percent
    money = DecimalField(max_digits=12, decimal_places=2)
    markup = Coalesce(
        F(f"{category_path}__markup_percent"),
        Value(default, output_field=money),
        output_field=money,
    )
    return Round(
        F(price_field) * (Value(HUNDRED, output_field=money) + markup) / Value(HUNDRED, output_field=money),
        2,
        output_field=money,
    )
