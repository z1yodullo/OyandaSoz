"""Начальная точка истории цен для уже существующих товаров (цена и наша цена на момент миграции)."""

from decimal import ROUND_HALF_UP, Decimal

from django.db import migrations


def forwards(apps, schema_editor):
    Listing = apps.get_model("listings", "Listing")
    PriceChange = apps.get_model("listings", "PriceChange")
    PlatformSettings = apps.get_model("core", "PlatformSettings")
    settings = PlatformSettings.objects.filter(pk=1).first()
    default = settings.default_markup_percent if settings else Decimal("0")
    rows = []
    for listing in Listing.objects.filter(price_changes__isnull=True).select_related("product__category"):
        markup = listing.product.category.markup_percent
        markup = default if markup is None else markup
        client = (listing.price * (100 + markup) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        rows.append(PriceChange(listing=listing, old_price=None, new_price=listing.price, client_price=client,
                                markup_percent=markup, reason="created", changed_at=listing.created_at))
    PriceChange.objects.bulk_create(rows)


class Migration(migrations.Migration):
    dependencies = [
        ("listings", "0002_pricechange"),
        ("core", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
