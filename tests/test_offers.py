"""
Отклики дилеров на заявки:
1) снабженец видит карточку с НАШЕЙ ценой, значком и районом — без фирмы, имени и контактов дилера;
2) менеджер получает уведомление о каждом отклике и видит в панели заявку, отклик, цену дилера и нашу;
3) у дилера — «Мои отклики» со статусами, уведомление при смене статуса;
4) один дилер — один отклик на заявку (правка, пока заявка открыта). Права — на сервере.
"""

from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.urls import reverse

from apps.core.models import District, PlatformSettings
from apps.notifications.models import Notification, NotificationKind
from apps.orders import services as order_services
from apps.procurement import services
from apps.procurement.models import DemandOffer, DemandStatus, OfferStatus

from .factories import DemandFactory, ListingFactory, verified_dealer_profile

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.save()


@pytest.fixture
def offer_setup():
    """Заявка и два дилера с подходящими товарами (у первого — две карточки одного товара)."""
    first = ListingFactory(price=Decimal("500"))
    dealer = first.dealer
    dealer.company_name = "ООО Секретный Склад"
    dealer.is_trusted = True
    dealer.save()
    user = dealer.user
    user.phone = "+992 90 777-88-99"
    user.first_name, user.last_name = "Рустам", "Дилеров"
    user.save()
    first.district = District.objects.create(name="Сино")
    first.save()
    second = ListingFactory(dealer=dealer, product=first.product, price=Decimal("450"))
    other = ListingFactory(product=first.product, price=Decimal("520"))
    demand = DemandFactory(product=first.product)
    return demand, dealer, first, second, other


# --- 4. Один отклик на дилера ---------------------------------------------------------------------


def test_one_offer_per_dealer_edit_instead_of_duplicate(offer_setup):
    demand, dealer, first, second, _other = offer_setup
    offer = services.make_offer(dealer, demand, first)
    edited = services.make_offer(dealer, demand, second)  # другой товар — тот же отклик
    assert edited.pk == offer.pk
    assert DemandOffer.objects.filter(demand=demand, dealer=dealer).count() == 1
    offer.refresh_from_db()
    assert offer.listing == second and offer.status == OfferStatus.ACTIVE
    with pytest.raises(IntegrityError):  # и на уровне БД
        DemandOffer.objects.create(demand=demand, dealer=dealer, listing=first)


def test_edit_only_while_demand_open(offer_setup):
    demand, dealer, first, second, _other = offer_setup
    offer = services.make_offer(dealer, demand, first)
    services.close_demand(demand)
    with pytest.raises(services.DemandError):
        services.make_offer(dealer, demand, second)
    offer.refresh_from_db()
    with pytest.raises(services.DemandError):
        services.withdraw_offer(dealer, offer)


def test_edit_via_page(client, offer_setup):
    demand, dealer, first, second, _other = offer_setup
    client.force_login(dealer.user)
    url = reverse("procurement:dealer_detail", args=[demand.pk])
    client.post(url, {"listing": first.pk})
    html = client.get(url).content.decode()
    assert "Ваш отклик" in html and "Изменить отклик" in html and "Отправлен" in html
    client.post(url, {"listing": second.pk})
    assert DemandOffer.objects.get(demand=demand, dealer=dealer).listing == second


# --- 1. Что видит снабженец -----------------------------------------------------------------------


def test_supplier_sees_card_without_dealer_identity(client, offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    services.make_offer(dealer, demand, first)
    client.force_login(demand.supplier.user)
    html = client.get(reverse("procurement:detail", args=[demand.pk])).content.decode()
    assert "550" in html  # НАША цена (500 + 10%)
    assert "Проверенный дилер" in html and "Сино" in html
    for secret in ("500,00", "ООО Секретный Склад", "Рустам", "Дилеров", dealer.user.email, "777-88-99", "777 88 99"):
        assert secret not in html, secret


# --- 2. Менеджер ----------------------------------------------------------------------------------


def test_manager_notified_about_each_offer_and_edit(manager, moderator, offer_setup):
    demand, dealer, first, second, other = offer_setup
    services.make_offer(dealer, demand, first)
    services.make_offer(other.dealer, demand, other)
    services.make_offer(dealer, demand, second)  # правка — тоже уведомление
    notes = Notification.objects.filter(recipient=manager, kind=NotificationKind.DEMAND_OFFER)
    assert notes.count() == 3
    note = notes.order_by("pk").first()
    assert note.url == reverse("panel:demand_detail", args=[demand.pk])
    assert "500" in note.text and "550" in note.text  # цена дилера и наша цена
    assert not Notification.objects.filter(recipient=moderator, kind=NotificationKind.DEMAND_OFFER).exists()


def test_panel_demand_shows_offer_with_both_prices(client, manager, moderator, offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    services.make_offer(dealer, demand, first)
    client.force_login(manager)
    html = client.get(reverse("panel:demand_detail", args=[demand.pk])).content.decode()
    assert "Цена дилера" in html and "500 сом." in html and "550 сом." in html  # money: неразрывный пробел
    assert "ООО Секретный Склад" in html and demand.supplier.user.email in html
    assert client.get(reverse("panel:demands"), {"tab": "offers"}).status_code == 200
    # модератор — без доступа к заявкам (это работа менеджера)
    client.force_login(moderator)
    assert client.get(reverse("panel:demand_detail", args=[demand.pk])).status_code == 403


# --- 3. Статусы и «Мои отклики» -------------------------------------------------------------------


def test_order_marks_chosen_and_not_selected_and_notifies(offer_setup):
    demand, dealer, first, _second, other = offer_setup
    mine = services.make_offer(dealer, demand, first)
    theirs = services.make_offer(other.dealer, demand, other)
    order_services.create_order(demand.supplier.user, other, quantity=demand.quantity,
                                delivery_address="Душанбе", demand=demand)
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert theirs.status == OfferStatus.ORDERED and mine.status == OfferStatus.NOT_SELECTED
    assert Notification.objects.filter(recipient=dealer.user, title__contains="Не выбран").exists()
    assert Notification.objects.filter(recipient=other.dealer.user, title__contains="Выбран").exists()


def test_close_demand_marks_offers_closed(offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    offer = services.make_offer(dealer, demand, first)
    services.close_demand(demand)
    offer.refresh_from_db()
    assert demand.status == DemandStatus.CLOSED and offer.status == OfferStatus.DEMAND_CLOSED
    assert Notification.objects.filter(recipient=dealer.user, title__contains="Заявка закрыта").exists()


def test_withdrawn_offer_not_touched_on_close(offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    offer = services.make_offer(dealer, demand, first)
    services.withdraw_offer(dealer, offer)
    services.close_demand(demand)
    offer.refresh_from_db()
    assert offer.status == OfferStatus.WITHDRAWN


def test_my_offers_tab(client, offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    services.make_offer(dealer, demand, first)
    services.close_demand(demand)
    client.force_login(dealer.user)
    html = client.get(reverse("procurement:dealer_list"), {"tab": "offers"}).content.decode()
    assert "Мои отклики" in html and f"#{demand.pk}" in html and "Заявка закрыта" in html
    # закрытую заявку дилер, откликавшийся на неё, видит
    assert client.get(reverse("procurement:dealer_detail", args=[demand.pk])).status_code == 200


# --- Права на сервере -----------------------------------------------------------------------------


def test_dealers_see_only_their_offers(client, offer_setup):
    demand, dealer, first, _second, other = offer_setup
    services.make_offer(dealer, demand, first)
    foreign = services.make_offer(other.dealer, demand, other)
    client.force_login(dealer.user)
    page = client.get(reverse("procurement:dealer_list"), {"tab": "offers"}).context["page"]
    assert [o.dealer_id for o in page.object_list] == [dealer.pk]
    detail = client.get(reverse("procurement:dealer_detail", args=[demand.pk])).content.decode()
    assert other.dealer.user.email not in detail and demand.supplier.user.email not in detail
    # чужой отклик отозвать нельзя
    assert client.post(reverse("procurement:dealer_withdraw", args=[foreign.pk])).status_code == 404
    foreign.refresh_from_db()
    assert foreign.status == OfferStatus.ACTIVE


def test_supplier_and_strangers_cannot_use_dealer_pages(client, offer_setup):
    demand, dealer, first, _second, _other = offer_setup
    offer = services.make_offer(dealer, demand, first)
    client.force_login(demand.supplier.user)
    assert client.get(reverse("procurement:dealer_list"), {"tab": "offers"}).status_code == 403
    assert client.post(reverse("procurement:dealer_withdraw", args=[offer.pk])).status_code == 403
    # чужая заявка снабженца недоступна другому снабженцу
    stranger = DemandFactory().supplier.user
    client.force_login(stranger)
    assert client.get(reverse("procurement:detail", args=[demand.pk])).status_code == 404


def test_dealer_cannot_offer_foreign_listing_via_form(client, offer_setup):
    demand, dealer, _first, _second, other = offer_setup
    client.force_login(dealer.user)
    client.post(reverse("procurement:dealer_detail", args=[demand.pk]), {"listing": other.pk})
    assert not DemandOffer.objects.filter(dealer=dealer).exists()


def test_unverified_dealer_listing_never_offered():
    dealer = verified_dealer_profile()
    listing = ListingFactory(dealer=dealer)
    demand = DemandFactory(product=listing.product)
    dealer.verification_status = "pending"
    dealer.save()
    with pytest.raises(services.DemandError):
        services.make_offer(dealer, demand, listing)
