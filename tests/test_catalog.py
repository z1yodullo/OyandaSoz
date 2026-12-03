"""Каталог: фильтры, сортировка, поиск, страница товара, скрытие цены дилера."""

from decimal import Decimal

import pytest
from django.urls import reverse
from freezegun import freeze_time

from apps.core.models import PlatformSettings

from .factories import (
    CategoryFactory,
    DistrictFactory,
    GradeFactory,
    ListingFactory,
    ProductFactory,
    verified_dealer_profile,
)

pytestmark = pytest.mark.django_db


def _ids(response):
    return {listing.pk for listing in response.context["page"].object_list}


@pytest.fixture
def markup_10():
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.save()


@pytest.fixture
def cement(db):
    category = CategoryFactory(name="Цемент и сухие смеси")
    product = ProductFactory(category=category, name="Цемент (мешок 50 кг)")
    return {"category": category, "product": product, "m400": GradeFactory(product=product, name="М400"),
            "m500": GradeFactory(product=product, name="М500")}


def test_filters_by_category_product_grade(client, cement):
    m400 = ListingFactory(product=cement["product"], grade=cement["m400"])
    m500 = ListingFactory(product=cement["product"], grade=cement["m500"])
    other = ListingFactory()
    url = reverse("listings:catalog")

    assert _ids(client.get(url)) == {m400.pk, m500.pk, other.pk}
    assert _ids(client.get(url, {"category": cement["category"].pk})) == {m400.pk, m500.pk}
    params = {"category": cement["category"].pk, "product": cement["product"].pk, "grade": cement["m500"].pk}
    assert _ids(client.get(url, params)) == {m500.pk}


def test_stale_product_param_from_other_category_is_ignored(client, cement):
    """Сменили категорию, а товар в форме остался от старой — фильтр по товару сбрасывается."""
    m400 = ListingFactory(product=cement["product"], grade=cement["m400"])
    other_cat = CategoryFactory()
    response = client.get(reverse("listings:catalog"), {"category": cement["category"].pk, "product": 999999})
    assert _ids(response) == {m400.pk}
    response = client.get(reverse("listings:catalog"), {"category": other_cat.pk, "product": cement["product"].pk})
    assert _ids(response) == set()


def test_garbage_params_do_not_crash(client):
    response = client.get(reverse("listings:catalog"), {"category": "abc", "product": "x", "price_min": "дёшево"})
    assert response.status_code == 200
    assert client.get(reverse("catalog:htmx_products"), {"category": "abc"}).status_code == 200


def test_price_filter_and_sort_use_client_price(client, markup_10):
    cheap = ListingFactory(price=Decimal("100"))   # наша цена 110
    mid = ListingFactory(price=Decimal("200"))     # 220
    pricey = ListingFactory(price=Decimal("300"))  # 330
    url = reverse("listings:catalog")

    # 105–215 по НАШЕЙ цене: 110 входит, 220 — нет
    assert _ids(client.get(url, {"price_min": "105", "price_max": "215"})) == {cheap.pk}
    ordered = [x.pk for x in client.get(url, {"sort": "price"}).context["page"]]
    assert ordered == [cheap.pk, mid.pk, pricey.pk]
    ordered = [x.pk for x in client.get(url, {"sort": "-price"}).context["page"]]
    assert ordered == [pricey.pk, mid.pk, cheap.pk]


def test_sort_by_update_date_default(client):
    with freeze_time("2026-12-01 10:00"):
        older = ListingFactory()
    with freeze_time("2026-12-02 10:00"):
        newer = ListingFactory()
    with freeze_time("2026-12-03 10:00"):
        ordered = [x.pk for x in client.get(reverse("listings:catalog")).context["page"]]
    assert ordered == [newer.pk, older.pk]


def test_verified_only_and_district(client):
    sino = DistrictFactory(name="Сино")
    trusted = ListingFactory(dealer=verified_dealer_profile(trusted=True), district=sino)
    plain = ListingFactory()
    url = reverse("listings:catalog")
    assert _ids(client.get(url, {"verified": "on"})) == {trusted.pk}
    assert _ids(client.get(url, {"district": sino.pk})) == {trusted.pk}
    assert plain.pk in _ids(client.get(url))


@pytest.mark.parametrize("query", ["цем", "Цемента", "цемент м500", "м500", "сухие"])
def test_full_text_search(client, cement, query):
    m500 = ListingFactory(product=cement["product"], grade=cement["m500"])
    ListingFactory(product=ProductFactory(name="Арматура A500C"))
    assert _ids(client.get(reverse("listings:catalog"), {"q": query})) == {m500.pk}


def test_search_reindexes_on_product_rename(client, cement):
    listing = ListingFactory(product=cement["product"], grade=cement["m400"])
    product = cement["product"]
    product.name = "Портландцемент"
    product.save()
    assert _ids(client.get(reverse("listings:catalog"), {"q": "портланд"})) == {listing.pk}


def test_search_with_special_characters_is_safe(client):
    response = client.get(reverse("listings:catalog"), {"q": "'):* & | ! <-> ;--"})
    assert response.status_code == 200


def test_htmx_returns_only_results(client):
    ListingFactory()
    response = client.get(reverse("listings:catalog"), HTTP_HX_REQUEST="true", HTTP_HX_TARGET="results")
    assert response.status_code == 200
    assert "<html" not in response.content.decode()


# --- Цена дилера не утекает -------------------------------------------------------------


def test_dealer_price_not_shown_to_buyers(client, supplier, markup_10):
    listing = ListingFactory(price=Decimal("777.00"))  # наша цена 854,70
    for user in (None, supplier):
        if user:
            client.force_login(user)
        for url in (reverse("listings:catalog"), reverse("listings:detail", args=[listing.pk])):
            html = client.get(url).content.decode()
            assert "854,70" in html
            assert "777" not in html


def test_dealer_price_shown_to_owner_and_team(client, manager, markup_10):
    listing = ListingFactory(price=Decimal("777.00"))
    url = reverse("listings:detail", args=[listing.pk])
    for user in (listing.dealer.user, manager):
        client.force_login(user)
        assert "777" in client.get(url).content.decode()


def test_other_dealer_does_not_see_dealer_price(client, markup_10):
    listing = ListingFactory(price=Decimal("777.00"))
    client.force_login(verified_dealer_profile().user)
    assert "777" not in client.get(reverse("listings:detail", args=[listing.pk])).content.decode()


# --- Страница товара -------------------------------------------------------------------


def test_hidden_listing_404_for_public_but_owner_can_preview(client, supplier):
    listing = ListingFactory(is_active=False)
    url = reverse("listings:detail", args=[listing.pk])
    assert client.get(url).status_code == 404
    client.force_login(supplier)
    assert client.get(url).status_code == 404
    client.force_login(listing.dealer.user)
    assert client.get(url).status_code == 200


def test_detail_hides_dealer_contacts(client):
    listing = ListingFactory()
    listing.dealer.user.phone = "+992 90 999 88 77"
    listing.dealer.user.save()
    listing.dealer.company_name = "Секретная Компания"
    listing.dealer.save()
    html = client.get(reverse("listings:detail", args=[listing.pk])).content.decode()
    assert "999 88 77" not in html
    assert listing.dealer.user.email not in html
    assert "Секретная Компания" not in html
