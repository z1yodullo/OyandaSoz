"""
Подбор дилеров по формуле: правильный порядок, веса из настроек, нужный объём, отмены по вине дилера,
снабженец не получает ни цену дилера, ни имя дилера, ни оценки; команда видит разбивку.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.core.models import PlatformSettings
from apps.listings.models import Listing, RankingSettings
from apps.listings.ranking import rank
from apps.orders.models import CancelFault, Order, OrderStatus
from apps.procurement import services as procurement

from .factories import DemandFactory, ListingFactory, ProductFactory, verified_dealer_profile, verified_supplier

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = D("10")
    s.save()


def _dealer(name, trust=50, level="newcomer", rating=None):
    dealer = verified_dealer_profile()
    dealer.company_name = name
    dealer.trust_score, dealer.level, dealer.rating_bayes = trust, level, rating
    dealer.save()
    return dealer


def _ranked(product, quantity=None, settings=None):
    return rank(Listing.objects.for_catalog().filter(product=product), quantity, settings)


def test_cheaper_wins_with_price_only_weights():
    product = ProductFactory()
    expensive = ListingFactory(product=product, price=D("120"), dealer=_dealer("Дорогой", trust=100, level="expert"))
    cheap = ListingFactory(product=product, price=D("100"), dealer=_dealer("Дешёвый", trust=0))
    weights = RankingSettings(weight_price=100, weight_trust=0, weight_rating=0, weight_level=0, weight_volume=0,
                              weight_freshness=0, weight_cancels=0)
    order = [r.listing.pk for r in _ranked(product, settings=weights)]
    assert order == [cheap.pk, expensive.pk]


def test_reliability_beats_small_price_difference():
    product = ProductFactory()
    cheap_unreliable = ListingFactory(product=product, price=D("100"), dealer=_dealer("А", trust=10))
    reliable = ListingFactory(product=product, price=D("102"), dealer=_dealer("Б", trust=95, level="expert", rating=D("4.8")))
    weights = RankingSettings(weight_price=30, weight_trust=40, weight_rating=20, weight_level=10, weight_volume=0,
                              weight_freshness=0, weight_cancels=0)
    ranked = _ranked(product, settings=weights)
    assert [r.listing.pk for r in ranked] == [reliable.pk, cheap_unreliable.pk]
    top = ranked[0]
    labels = [row[0] for row in top.breakdown]
    assert "надёжность" in labels and sum(row[1] for row in top.breakdown) in (99, 100, 101)


def test_volume_and_min_batch():
    product = ProductFactory()
    no_stock = ListingFactory(product=product, price=D("100"), stock_quantity=D("5"))
    enough = ListingFactory(product=product, price=D("100"), stock_quantity=D("50"))
    unknown = ListingFactory(product=product, price=D("100"), stock_quantity=None)
    weights = RankingSettings(weight_price=0, weight_trust=0, weight_rating=0, weight_level=0, weight_volume=100,
                              weight_freshness=0, weight_cancels=0)
    order = [r.listing.pk for r in _ranked(product, quantity=D("20"), settings=weights)]
    assert order == [enough.pk, unknown.pk, no_stock.pk]


def test_dealer_cancels_lower_score():
    product = ProductFactory()
    good = ListingFactory(product=product, price=D("100"))
    bad = ListingFactory(product=product, price=D("100"))
    supplier = verified_supplier()
    for fault in (CancelFault.DEALER, CancelFault.DEALER):
        Order.objects.create(
            supplier=supplier.supplier_profile, dealer=bad.dealer, listing=bad, product=product, title="x",
            unit_name="шт", quantity=D("1"), dealer_price=D("100"), markup_percent=D("10"), client_price=D("110"),
            prepayment_percent=D("30"), delivery_address="x", status=OrderStatus.CANCELLED, cancel_fault=fault)
    weights = RankingSettings(weight_price=0, weight_trust=0, weight_rating=0, weight_level=0, weight_volume=0,
                              weight_freshness=0, weight_cancels=100)
    ranked = _ranked(product, settings=weights)
    assert ranked[0].listing.pk == good.pk and ranked[1].values["cancels"] == 0.0


def test_freshness():
    product = ProductFactory()
    old = ListingFactory(product=product, price=D("100"), confirmed_at=timezone.now() - timedelta(days=6))
    fresh = ListingFactory(product=product, price=D("100"))
    weights = RankingSettings(weight_price=0, weight_trust=0, weight_rating=0, weight_level=0, weight_volume=0,
                              weight_freshness=100, weight_cancels=0)
    assert [r.listing.pk for r in _ranked(product, settings=weights)] == [fresh.pk, old.pk]


def test_weights_from_settings_change_order():
    product = ProductFactory()
    cheap = ListingFactory(product=product, price=D("100"), dealer=_dealer("А", trust=0))
    trusted = ListingFactory(product=product, price=D("150"), dealer=_dealer("Б", trust=100))
    s = RankingSettings.load()
    s.weight_price, s.weight_trust = 100, 0
    s.weight_rating = s.weight_level = s.weight_volume = s.weight_freshness = s.weight_cancels = 0
    s.save()
    assert _ranked(product)[0].listing.pk == cheap.pk
    s.weight_price, s.weight_trust = 0, 100
    s.save()
    assert _ranked(product)[0].listing.pk == trusted.pk


def test_demand_matches_use_ranking_and_hide_dealer(client):
    product = ProductFactory()
    ListingFactory(product=product, price=D("77.77"), dealer=_dealer("ООО Тайный Дилер", trust=10))
    best = ListingFactory(product=product, price=D("80"), dealer=_dealer("ООО Скрытый Лидер", trust=100,
                                                                         level="expert", rating=D("5")))
    demand = DemandFactory(product=product, quantity=D("10"))
    assert procurement.ranked_matches(demand)[0].listing.pk == best.pk
    client.force_login(demand.supplier.user)
    response = client.get(reverse("procurement:detail", args=[demand.pk]))
    html = response.content.decode()
    for secret in ("Тайный", "Скрытый", "77,77", "Оценка подбора"):
        assert secret not in html
    assert "85,55" in html  # наша цена 77,77 + 10%
    # в контекст снабженца уходят только карточки, без оценок
    assert all(isinstance(m, Listing) for m in response.context["matches"])


def test_catalog_recommended_sort_hides_scores(client, supplier):
    product = ProductFactory()
    ListingFactory(product=product, price=D("100"), dealer=_dealer("ООО Тайный", trust=0))
    top = ListingFactory(product=product, price=D("100"), dealer=_dealer("ООО Лидер", trust=100, level="expert"))
    client.force_login(supplier)
    response = client.get(reverse("listings:catalog"))
    assert response.context["page"].object_list[0].pk == top.pk
    html = response.content.decode()
    assert "Тайный" not in html and "Лидер" not in html and "Оценка подбора" not in html


def test_panel_shows_breakdown(client, manager, superuser):
    product = ProductFactory()
    ListingFactory(product=product, price=D("100"), dealer=_dealer("ООО Видимый Дилер"))
    demand = DemandFactory(product=product, quantity=D("10"))
    client.force_login(manager)
    html = client.get(reverse("panel:demand_detail", args=[demand.pk])).content.decode()
    assert "Оценка подбора" in html and "ООО Видимый Дилер" in html and "цена" in html
    assert client.get(reverse("panel:settings_ranking")).status_code == 403
    client.force_login(superuser)
    response = client.post(reverse("panel:settings_ranking"), {
        "weight_price": "50", "weight_trust": "50", "weight_rating": "0", "weight_level": "0", "weight_volume": "0",
        "weight_freshness": "0", "weight_cancels": "0"})
    assert response.status_code == 302 and RankingSettings.load().weight_price == 50
