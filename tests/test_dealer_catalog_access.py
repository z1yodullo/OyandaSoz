"""
Дилер не видит каталог: ни нашу цену с наценкой, ни товары и цены других дилеров.
Проверка на сервере (а не только скрытая ссылка); главная дилера после входа — «Мои товары».
"""

from decimal import Decimal

import pytest
from django.test import RequestFactory
from django.urls import reverse

from apps.accounts.adapters import AccountAdapter
from apps.core.models import PlatformSettings

from .factories import ListingFactory, verified_dealer_profile

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.save()


@pytest.fixture
def own_and_foreign():
    own = ListingFactory(price=Decimal("500"))
    foreign = ListingFactory(price=Decimal("777"), product=own.product)
    return own.dealer.user, own, foreign


def test_catalog_and_home_redirect_dealer_to_my_listings(client, own_and_foreign):
    dealer, _own, _foreign = own_and_foreign
    client.force_login(dealer)
    for url in (reverse("listings:catalog"), reverse("listings:catalog") + "?q=цемент", reverse("core:home")):
        response = client.get(url)
        assert response.status_code == 302 and response["Location"] == reverse("listings:dealer_list"), url
    # HTMX-запрос результатов каталога — тоже не отдаёт данные
    response = client.get(reverse("listings:catalog"), HTTP_HX_REQUEST="true", HTTP_HX_TARGET="results")
    assert response.status_code == 302


def test_dealer_cannot_open_foreign_listing(client, own_and_foreign):
    dealer, _own, foreign = own_and_foreign
    client.force_login(dealer)
    assert client.get(reverse("listings:detail", args=[foreign.pk])).status_code == 404


def test_dealer_own_listing_shows_only_his_price(client, own_and_foreign):
    dealer, own, _foreign = own_and_foreign
    client.force_login(dealer)
    response = client.get(reverse("listings:detail", args=[own.pk]))
    html = response.content.decode()
    assert response.status_code == 200
    assert "500\xa0сом." in html and "550" not in html  # своя цена есть, нашей (с наценкой) нет
    assert f'href="{reverse("listings:catalog")}' not in html  # ссылок в каталог нет


def test_my_listings_without_our_price(client, own_and_foreign):
    dealer, _own, _foreign = own_and_foreign
    client.force_login(dealer)
    html = client.get(reverse("listings:dealer_list")).content.decode()
    assert "500\xa0сом." in html and "550" not in html and "777" not in html


def test_dealer_menu_has_no_catalog(client, own_and_foreign):
    dealer, _own, _foreign = own_and_foreign
    client.force_login(dealer)
    html = client.get(reverse("listings:dealer_list")).content.decode()
    assert f'href="{reverse("listings:catalog")}"' not in html
    assert "Мои товары" in html


def test_buyers_still_see_catalog(client, supplier, own_and_foreign):
    _dealer, own, foreign = own_and_foreign
    for user in (None, supplier):
        if user:
            client.force_login(user)
        assert client.get(reverse("listings:catalog")).status_code == 200
        html = client.get(reverse("listings:detail", args=[foreign.pk])).content.decode()
        assert "854,70" in html or "854" in html  # наша цена 777 + 10%
        assert f'href="{reverse("listings:catalog")}"' in client.get(reverse("core:home")).content.decode()


def test_staff_sees_catalog(client, manager, own_and_foreign):
    _dealer, _own, foreign = own_and_foreign
    client.force_login(manager)
    assert client.get(reverse("listings:catalog")).status_code == 200
    assert client.get(reverse("listings:detail", args=[foreign.pk])).status_code == 200


def test_dealer_login_lands_on_my_listings(supplier):
    dealer = verified_dealer_profile().user
    request = RequestFactory().get("/")
    request.user = dealer
    assert AccountAdapter().get_login_redirect_url(request) == reverse("listings:dealer_list")
    request.user = supplier
    assert AccountAdapter().get_login_redirect_url(request) != reverse("listings:dealer_list")


def test_dealer_full_login_redirect(raw_client):
    from allauth.account.models import EmailAddress

    from .factories import PASSWORD

    dealer = verified_dealer_profile().user
    EmailAddress.objects.create(user=dealer, email=dealer.email, verified=True, primary=True)
    response = raw_client.post(reverse("account_login"), {"login": dealer.email, "password": PASSWORD})
    assert response.status_code == 302 and response["Location"] == reverse("listings:dealer_list")
