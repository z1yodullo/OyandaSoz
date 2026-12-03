"""Этап 3: заявки, автоподбор, уведомления, «Предложить свой товар», маскировка контактов."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.core.masking import mask_contacts
from apps.core.models import PlatformSettings
from apps.notifications.models import Notification, NotificationKind
from apps.procurement import services
from apps.procurement.models import BudgetType, Demand, DemandOffer, DemandStatus, OfferStatus

from .factories import (
    DemandFactory,
    DistrictFactory,
    GradeFactory,
    ListingFactory,
    ProductFactory,
    StaffFactory,
    verified_dealer_profile,
    verified_supplier,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def markup_10(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.save()


def _ids(qs):
    return [x.pk for x in qs]


# --- Автоподбор ---------------------------------------------------------------------------


def test_match_same_product_and_grade():
    grade = GradeFactory()
    other_grade = GradeFactory(product=grade.product)
    hit = ListingFactory(product=grade.product, grade=grade)
    ListingFactory(product=grade.product, grade=other_grade)
    ListingFactory()  # другой товар
    demand = DemandFactory(product=grade.product, grade=grade)
    assert _ids(services.match_listings(demand)) == [hit.pk]
    # без марки в заявке — подходят все марки
    demand.grade = None
    assert len(services.match_listings(demand)) == 2


def test_budget_per_unit_uses_our_price():
    product = ProductFactory()
    cheap = ListingFactory(product=product, price=Decimal("100"))   # наша 110
    ListingFactory(product=product, price=Decimal("101"))           # наша 111,10
    demand = DemandFactory(product=product, budget=Decimal("110"), budget_type=BudgetType.PER_UNIT)
    assert _ids(services.match_listings(demand)) == [cheap.pk]


def test_budget_total():
    product = ProductFactory()
    fits = ListingFactory(product=product, price=Decimal("100"))    # 110 × 10 = 1100
    ListingFactory(product=product, price=Decimal("110"))           # 121 × 10 = 1210
    demand = DemandFactory(product=product, quantity=Decimal("10"), budget=Decimal("1100"), budget_type=BudgetType.TOTAL)
    assert _ids(services.match_listings(demand)) == [fits.pk]


def test_no_budget_matches_all_and_min_batch_respected():
    product = ProductFactory()
    ok = ListingFactory(product=product, min_batch=Decimal("5"))
    ListingFactory(product=product, min_batch=Decimal("50"))  # партия больше нужного
    demand = DemandFactory(product=product, quantity=Decimal("10"))
    assert _ids(services.match_listings(demand)) == [ok.pk]


def test_district_is_not_a_filter():
    product = ProductFactory()
    far = ListingFactory(product=product, district=DistrictFactory(name="Фирдавси"))
    demand = DemandFactory(product=product, district=DistrictFactory(name="Сино"))
    assert _ids(services.match_listings(demand)) == [far.pk]


def test_order_trusted_first_then_price():
    product = ProductFactory()
    cheap = ListingFactory(product=product, price=Decimal("90"))
    trusted_expensive = ListingFactory(product=product, price=Decimal("120"), dealer=verified_dealer_profile(trusted=True))
    mid = ListingFactory(product=product, price=Decimal("100"))
    demand = DemandFactory(product=product)
    assert _ids(services.match_listings(demand)) == [trusted_expensive.pk, cheap.pk, mid.pk]


def test_hidden_and_unverified_listings_not_matched(dealer):
    product = ProductFactory()
    ListingFactory(product=product, confirmed_at=timezone.now() - timedelta(days=8))
    ListingFactory(product=product, dealer=dealer.dealer_profile)  # дилер не подтверждён
    assert not services.match_listings(DemandFactory(product=product)).exists()


# --- Размещение заявки ---------------------------------------------------------------------


def _demand_data(product, **extra):
    data = {"category": product.category_id, "product": product.pk, "grade": "", "quantity": "10",
            "budget_type": "per_unit", "budget": "", "district": "", "needed_by": "", "comment": ""}
    data.update(extra)
    return data


def test_unverified_supplier_redirected_to_verification(client, supplier):
    client.force_login(supplier)
    response = client.get(reverse("procurement:create"))
    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:verification")


def test_dealer_cannot_create_demand(client, dealer):
    client.force_login(dealer)
    assert client.get(reverse("procurement:create")).status_code == 403


def test_create_demand_notifies_matching_dealers_once(client, django_capture_on_commit_callbacks):
    product = ProductFactory()
    matching = ListingFactory(product=product)
    ListingFactory(product=product, dealer=matching.dealer)  # второй товар того же дилера — одно уведомление
    other = ListingFactory()  # другой товар — не уведомляем
    user = verified_supplier()
    client.force_login(user)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("procurement:create"), _demand_data(product))
    demand = Demand.objects.get(supplier__user=user)
    assert response.status_code == 302 and response["Location"] == reverse("procurement:detail", args=[demand.pk])

    notes = Notification.objects.filter(kind=NotificationKind.DEMAND_MATCH)
    assert notes.filter(recipient=matching.dealer.user).count() == 1
    assert not notes.filter(recipient=other.dealer.user).exists()
    # повторный запуск не дублирует
    assert services.notify_dealers_about_demand(demand) == 0


def test_create_form_prefilled_from_product_page(client):
    grade = GradeFactory()
    client.force_login(verified_supplier())
    response = client.get(reverse("procurement:create"), {"product": grade.product_id, "grade": grade.pk})
    form = response.context["form"]
    assert form.initial["product"] == grade.product_id
    assert form.initial["category"] == grade.product.category_id


def test_past_date_and_foreign_grade_rejected(client):
    product = ProductFactory()
    client.force_login(verified_supplier())
    data = _demand_data(product, grade=GradeFactory().pk, needed_by="2020-01-01")
    response = client.post(reverse("procurement:create"), data)
    assert response.status_code == 200
    assert {"grade", "needed_by"} <= set(response.context["form"].errors)


# --- Страница заявки снабженца ---------------------------------------------------------------


def test_supplier_sees_matches_with_our_price_only(client):
    listing = ListingFactory(price=Decimal("777.00"))  # наша 854,70
    demand = DemandFactory(product=listing.product)
    client.force_login(demand.supplier.user)
    html = client.get(reverse("procurement:detail", args=[demand.pk])).content.decode()
    assert "854,70" in html
    assert "777" not in html
    assert f"listing={listing.pk}" in html  # кнопка «Заказать через нас»


def test_foreign_demand_404(client):
    demand = DemandFactory()
    client.force_login(verified_supplier())
    assert client.get(reverse("procurement:detail", args=[demand.pk])).status_code == 404


def test_close_demand(client):
    demand = DemandFactory()
    client.force_login(demand.supplier.user)
    client.post(reverse("procurement:close", args=[demand.pk]))
    demand.refresh_from_db()
    assert demand.status == DemandStatus.CLOSED


# --- Раздел дилера ---------------------------------------------------------------------------


def test_dealer_list_by_my_products_by_default(client):
    listing = ListingFactory()
    mine = DemandFactory(product=listing.product)
    other = DemandFactory()
    client.force_login(listing.dealer.user)
    page = client.get(reverse("procurement:dealer_list")).context["page"]
    assert [d.pk for d in page] == [mine.pk]
    page = client.get(reverse("procurement:dealer_list"), {"all": "1"}).context["page"]
    assert {d.pk for d in page} == {mine.pk, other.pk}


def test_dealer_does_not_see_supplier_budget_or_contacts(client):
    listing = ListingFactory()
    demand = DemandFactory(
        product=listing.product,
        budget=Decimal("4321"),
        comment="Звоните +992 90 123-45-67 или пишите boss@stroy.tj, телеграм @stroyboss",
    )
    demand.supplier.company_name = "ООО Секрет"
    demand.supplier.save()
    client.force_login(listing.dealer.user)
    html = client.get(reverse("procurement:dealer_detail", args=[demand.pk])).content.decode()
    for secret in ("4321", "123-45-67", "boss@stroy.tj", "@stroyboss", demand.supplier.user.email, "ООО Секрет"):
        assert secret not in html
    assert "***" in html


def test_supplier_cannot_open_dealer_pages(client):
    client.force_login(verified_supplier())
    assert client.get(reverse("procurement:dealer_list")).status_code == 403


# --- Предложения ----------------------------------------------------------------------------


def test_offer_notifies_supplier_and_team_and_shows_on_demand(client, manager):
    staff = manager  # уведомление об отклике — сотрудникам с разделом «Заказы»
    listing = ListingFactory(price=Decimal("500"))
    demand = DemandFactory(product=listing.product, budget=Decimal("1"))  # в бюджет не входит — но предложить можно
    client.force_login(listing.dealer.user)
    response = client.post(reverse("procurement:dealer_detail", args=[demand.pk]), {"listing": listing.pk})
    assert response.status_code == 302

    offer = DemandOffer.objects.get(demand=demand)
    assert offer.status == OfferStatus.ACTIVE and offer.dealer == listing.dealer
    assert Notification.objects.filter(recipient=demand.supplier.user, kind=NotificationKind.DEMAND_OFFER).exists()
    assert Notification.objects.filter(recipient=staff, kind=NotificationKind.DEMAND_OFFER).exists()

    client.force_login(demand.supplier.user)
    response = client.get(reverse("procurement:detail", args=[demand.pk]))
    assert [x.pk for x in response.context["offers"]] == [listing.pk]
    html = response.content.decode()
    assert "550" in html and "500,00" not in html  # наша цена 550, цены дилера нет


def test_offer_rules():
    listing = ListingFactory()
    dealer = listing.dealer
    demand = DemandFactory(product=listing.product)
    services.make_offer(dealer, demand, listing)
    with pytest.raises(services.DemandError):  # повторно тот же товар — уже в отклике
        services.make_offer(dealer, demand, listing)
    with pytest.raises(services.DemandError):  # чужой товар
        services.make_offer(verified_dealer_profile(), demand, listing)
    with pytest.raises(services.DemandError):  # другой товар справочника
        services.make_offer(dealer, demand, ListingFactory(dealer=dealer))
    stale = ListingFactory(dealer=dealer, product=listing.product, confirmed_at=timezone.now() - timedelta(days=8))
    with pytest.raises(services.DemandError):  # скрыт правилом 7 дней
        services.make_offer(dealer, demand, stale)
    services.close_demand(demand)
    with pytest.raises(services.DemandError):  # заявка закрыта
        services.make_offer(dealer, demand, ListingFactory(dealer=dealer, product=listing.product))


def test_unverified_dealer_cannot_offer(dealer):
    listing = ListingFactory(dealer=dealer.dealer_profile)
    with pytest.raises(services.DemandError):
        services.make_offer(dealer.dealer_profile, DemandFactory(product=listing.product), listing)


def test_offer_form_lists_only_own_visible_listings_of_product(client):
    listing = ListingFactory()
    ListingFactory(product=listing.product)  # чужой
    ListingFactory(dealer=listing.dealer)    # свой, но другой товар
    demand = DemandFactory(product=listing.product)
    client.force_login(listing.dealer.user)
    form = client.get(reverse("procurement:dealer_detail", args=[demand.pk])).context["form"]
    assert list(form.fields["listing"].queryset) == [listing]


def test_withdraw_and_reoffer():
    listing = ListingFactory()
    demand = DemandFactory(product=listing.product)
    offer = services.make_offer(listing.dealer, demand, listing)
    services.withdraw_offer(listing.dealer, offer)
    assert not services.supplier_offers(demand).exists()
    services.make_offer(listing.dealer, demand, listing)
    offer.refresh_from_db()
    assert offer.status == OfferStatus.ACTIVE


def test_closed_demand_hidden_from_dealer_without_offer(client):
    listing = ListingFactory()
    demand = DemandFactory(product=listing.product, status=DemandStatus.CLOSED)
    client.force_login(listing.dealer.user)
    assert client.get(reverse("procurement:dealer_detail", args=[demand.pk])).status_code == 404


# --- Новый товар под открытую заявку ----------------------------------------------------------


def test_new_listing_notifies_supplier_and_dealer_once(client, django_capture_on_commit_callbacks):
    product = ProductFactory()
    demand = DemandFactory(product=product, budget=Decimal("200"))
    dealer = verified_dealer_profile()
    client.force_login(dealer.user)
    data = {"category": product.category_id, "product": product.pk, "grade": "", "price": "150",
            "min_batch": "1", "warehouse_address": "Душанбе", "is_active": "on"}
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("listings:dealer_create"), data)
    assert Notification.objects.filter(recipient=demand.supplier.user, kind=NotificationKind.DEMAND_MATCH).count() == 1
    assert Notification.objects.filter(recipient=dealer.user, kind=NotificationKind.DEMAND_MATCH).count() == 1

    # повторное сохранение — без повторных уведомлений
    listing = dealer.listings.get()
    assert services.notify_about_new_listing(listing) == {"suppliers": 0, "dealers": 0}


def test_too_expensive_new_listing_does_not_notify():
    product = ProductFactory()
    demand = DemandFactory(product=product, budget=Decimal("100"))
    listing = ListingFactory(product=product, price=Decimal("100"))  # наша 110 > 100
    assert services.notify_about_new_listing(listing) == {"suppliers": 0, "dealers": 0}
    assert not Notification.objects.filter(recipient=demand.supplier.user).exists()


# --- Маскировка контактов ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, secret",
    [
        ("+992 90 123 45 67", "123 45 67"),
        ("тел: 901234567", "901234567"),
        ("(90) 123-45-67", "123-45-67"),
        ("8 900 12 34 567", "34 567"),
        ("mail: ivan.petrov+stroy@mail.ru", "mail.ru"),
        ("t.me/stroyboss", "stroyboss"),
        ("wa.me/992901234567", "992901234567"),
        ("пишите @stroy_boss", "stroy_boss"),
    ],
)
def test_mask_contacts(text, secret):
    masked = mask_contacts(text)
    assert "***" in masked
    assert secret not in masked


@pytest.mark.parametrize(
    "text",
    ["Цемент М500, 50 мешков", "Арматура 12 мм, 3 тонны к 15.12.2026", "Нужно 120 м2", "Бюджет 1 500 000 сомони"],
)
def test_mask_keeps_normal_text(text):
    assert mask_contacts(text) == text
