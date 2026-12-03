"""Наша цена = цена дилера + наценка (категории или общая)."""

from decimal import Decimal

import pytest

from apps.catalog.pricing import apply_markup, client_price, markup_percent_for
from apps.core.models import PlatformSettings
from apps.listings.models import Listing

from .factories import CategoryFactory, ListingFactory, ProductFactory

pytestmark = pytest.mark.django_db


def _set_default_markup(value):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal(value)
    s.save()


def test_category_markup_overrides_default():
    _set_default_markup("10")
    plain = CategoryFactory(markup_percent=None)
    special = CategoryFactory(markup_percent=Decimal("15"))
    assert markup_percent_for(plain) == Decimal("10")
    assert markup_percent_for(special) == Decimal("15")
    assert client_price(Decimal("100"), plain) == Decimal("110.00")
    assert client_price(Decimal("100"), special) == Decimal("115.00")


@pytest.mark.parametrize(
    "price,markup,expected",
    [
        ("10.05", "10", "11.06"),  # 11.055 → 11.06 (половина — вверх)
        ("33.33", "7.5", "35.83"),  # 35.82975
        ("1", "0", "1.00"),
    ],
)
def test_rounding_half_up(price, markup, expected):
    assert apply_markup(Decimal(price), Decimal(markup)) == Decimal(expected)


@pytest.mark.parametrize("dealer_price", ["10.05", "33.33", "1234.57", "0.05"])
def test_db_expression_matches_python(dealer_price):
    """Цена в каталоге (из SQL) совпадает с расчётом в Python до дирама."""
    _set_default_markup("7.5")
    product = ProductFactory(category=CategoryFactory(markup_percent=None))
    listing = ListingFactory(product=product, price=Decimal(dealer_price))
    from_db = Listing.objects.with_client_price().get(pk=listing.pk).client_price_value
    assert from_db == client_price(Decimal(dealer_price), product.category)
