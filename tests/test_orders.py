"""Этап 4: заказы, суммы, предоплата и остаток, статусы, платежи наличными, админка, сводка."""

from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.core.models import PlatformSettings
from apps.notifications.models import Notification, NotificationKind
from apps.orders import services
from apps.orders.models import Order, OrderStatus, Payment, PaymentKind
from apps.orders.reports import build_summary
from apps.procurement import services as demand_services
from apps.procurement.models import DemandStatus, OfferStatus

from .factories import (
    CategoryFactory,
    DemandFactory,
    ListingFactory,
    ProductFactory,
    StaffFactory,
    verified_dealer_profile,
    verified_supplier,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _admin_open_to_staff(settings):
    """
    Здесь проверяются права ВНУТРИ Django admin для сотрудников — вторая линия защиты на случай
    ADMIN_SUPERUSER_ONLY=False (по умолчанию в админку пускается только суперадмин).
    """
    settings.ADMIN_SUPERUSER_ONLY = False


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.default_prepayment_percent = Decimal("30")
    s.save()


def _order(listing=None, quantity="10", user=None, **kw):
    listing = listing or ListingFactory(price=Decimal("100"))
    user = user or verified_supplier()
    return services.create_order(user, listing, quantity=Decimal(quantity), delivery_address="Душанбе, Сино", **kw)


def _pay(order, kind, amount, user=None):
    return services.add_payment(order, kind, Decimal(amount), user or StaffFactory())


# --- Оформление -----------------------------------------------------------------------------


def test_create_order_snapshots_prices_and_notifies(client):
    staff = StaffFactory()
    category = CategoryFactory(markup_percent=Decimal("15"))
    listing = ListingFactory(price=Decimal("200"), product=ProductFactory(category=category))
    user = verified_supplier()
    client.force_login(user)
    response = client.post(
        reverse("orders:create") + f"?listing={listing.pk}",
        {"quantity": "5", "delivery_address": "Душанбе, Рудаки 1", "desired_date": "", "comment": "к 9 утра"},
    )
    order = Order.objects.get()
    assert response["Location"] == reverse("orders:detail", args=[order.pk])
    assert order.dealer_price == Decimal("200")
    assert order.markup_percent == Decimal("15")
    assert order.client_price == Decimal("230.00")
    assert order.prepayment_percent == Decimal("30")
    assert order.status == OrderStatus.NEW
    assert order.status_changes.get().changed_by == user
    assert Notification.objects.filter(recipient=staff, kind=NotificationKind.ORDER).exists()
    assert Notification.objects.filter(recipient=listing.dealer.user, kind=NotificationKind.ORDER).exists()

    # карточка дилера подорожала — заказ не меняется
    listing.price = Decimal("999")
    listing.save()
    order.refresh_from_db()
    assert order.client_price == Decimal("230.00")


def test_order_from_demand_closes_demand_and_offer():
    listing = ListingFactory()
    demand = DemandFactory(product=listing.product)
    offer = demand_services.make_offer(listing.dealer, demand, listing)
    order = _order(listing, user=demand.supplier.user, demand=demand)
    demand.refresh_from_db()
    offer.refresh_from_db()
    assert order.demand == demand and order.offer == offer
    assert demand.status == DemandStatus.ORDERED
    assert offer.status == OfferStatus.ORDERED


def test_cannot_order_by_foreign_demand():
    listing = ListingFactory()
    demand = DemandFactory(product=listing.product)
    with pytest.raises(services.OrderError):
        _order(listing, demand=demand)  # другой снабженец


def test_unverified_supplier_and_dealer_cannot_order(client, supplier, dealer):
    listing = ListingFactory()
    url = reverse("orders:create") + f"?listing={listing.pk}"
    client.force_login(supplier)
    assert client.get(url)["Location"] == reverse("accounts:verification")
    client.force_login(dealer)
    assert client.get(url).status_code == 403
    with pytest.raises(services.OrderError):
        services.create_order(supplier, listing, quantity=Decimal("1"), delivery_address="x")


def test_quantity_rules(client):
    listing = ListingFactory(min_batch=Decimal("10"), stock_quantity=Decimal("50"))
    client.force_login(verified_supplier())
    url = reverse("orders:create") + f"?listing={listing.pk}"
    for qty in ("5", "60"):
        response = client.post(url, {"quantity": qty, "delivery_address": "Душанбе"})
        assert response.status_code == 200 and "quantity" in response.context["form"].errors
    assert not Order.objects.exists()


def test_hidden_listing_cannot_be_ordered(client):
    listing = ListingFactory(is_active=False)
    client.force_login(verified_supplier())
    assert client.get(reverse("orders:create"), {"listing": listing.pk}).status_code == 404


# --- Суммы -----------------------------------------------------------------------------------


def test_totals_prepayment_and_balance():
    order = _order(quantity="3")             # наша 110 × 3 = 330
    order.delivery_cost = Decimal("45.50")
    order.prepayment_percent = Decimal("25")
    order.save()
    assert order.goods_total == Decimal("330.00")
    assert order.client_total == Decimal("375.50")
    assert order.prepayment_amount == Decimal("93.88")  # 93.875 → ROUND_HALF_UP
    assert order.dealer_total == Decimal("300.00")
    assert order.margin == Decimal("30.00")
    assert order.client_due == Decimal("375.50")


def test_zero_and_full_prepayment():
    order = _order()
    order.prepayment_percent = Decimal("0")
    assert order.prepayment_amount == 0
    order.prepayment_percent = Decimal("100")
    assert order.prepayment_amount == order.client_total


def test_recalculate_markup_and_price():
    order = _order()  # дилер 100, наценка 10 → 110
    order.markup_percent = Decimal("12.5")
    services.recalculate_prices(order, {"markup_percent"})
    assert order.client_price == Decimal("112.50")
    order.client_price = Decimal("120")
    services.recalculate_prices(order, {"client_price"})
    assert order.markup_percent == Decimal("20.00")


# --- Статусы и платежи ------------------------------------------------------------------------


def test_full_happy_path_with_auto_prepaid():
    manager = StaffFactory()
    order = _order()                            # итого 1100, предоплата 330
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    order.refresh_from_db()
    assert order.manager == manager             # взявший в работу становится менеджером заказа

    with pytest.raises(services.OrderError):    # без предоплаты дальше нельзя
        services.change_status(order, OrderStatus.PREPAID, manager)
    _pay(order, PaymentKind.PREPAYMENT, "200", manager)
    order.refresh_from_db()
    assert order.status == OrderStatus.CONFIRMED and order.prepayment_due == Decimal("130.00")
    _pay(order, PaymentKind.PREPAYMENT, "130", manager)
    order.refresh_from_db()
    assert order.status == OrderStatus.PREPAID  # перешёл сам

    services.change_status(order, OrderStatus.DELIVERING, manager)
    services.change_status(order, OrderStatus.DELIVERED, manager)
    with pytest.raises(services.OrderError):    # остаток не оплачен
        services.change_status(order, OrderStatus.COMPLETED, manager)
    _pay(order, PaymentKind.BALANCE, "770", manager)
    services.change_status(order, OrderStatus.COMPLETED, manager)
    order.refresh_from_db()
    assert order.client_due == 0

    history = [(c.from_status, c.to_status) for c in order.status_changes.all()]
    assert history == [
        ("", "new"), ("new", "confirmed"), ("confirmed", "prepaid"),
        ("prepaid", "delivering"), ("delivering", "delivered"), ("delivered", "completed"),
    ]
    assert all(c.changed_by for c in order.status_changes.all())
    assert Notification.objects.filter(recipient=order.supplier.user, title__contains="Завершён").exists()


def test_invalid_transition_and_cancel_needs_reason():
    manager = StaffFactory()
    order = _order()
    with pytest.raises(services.OrderError):
        services.change_status(order, OrderStatus.DELIVERED, manager)
    with pytest.raises(services.OrderError):
        services.change_status(order, OrderStatus.CANCELLED, manager, comment="  ")
    services.change_status(order, OrderStatus.CANCELLED, manager, comment="Нет в наличии")
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    with pytest.raises(services.OrderError):  # из отменённого никуда
        services.change_status(order, OrderStatus.CONFIRMED, manager)


def test_payment_validation():
    order = _order()  # клиент 1100, дилер 1000
    with pytest.raises(services.OrderError):
        _pay(order, PaymentKind.PREPAYMENT, "1100.01")      # переплата клиента
    with pytest.raises(services.OrderError):
        _pay(order, PaymentKind.REFUND, "1")                # возврат без оплаты
    with pytest.raises(services.OrderError):
        _pay(order, PaymentKind.DEALER, "1000.01")          # переплата дилеру
    with pytest.raises(services.OrderError):
        services.validate_payment(order, PaymentKind.BALANCE, Decimal("600"), pending=[(PaymentKind.BALANCE, Decimal("600"))])
    _pay(order, PaymentKind.DEALER, "1000")
    order.refresh_payments()
    assert order.dealer_due == 0


def test_cancelled_order_accepts_only_refund_and_tracks_refund_due():
    manager = StaffFactory()
    order = _order()
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    _pay(order, PaymentKind.PREPAYMENT, "100", manager)
    services.change_status(order, OrderStatus.CANCELLED, manager, comment="Клиент передумал")
    order.refresh_from_db()
    assert order.refund_due == Decimal("100") and order.client_due == 0 and order.dealer_due == 0
    with pytest.raises(services.OrderError):
        _pay(order, PaymentKind.BALANCE, "10", manager)
    _pay(order, PaymentKind.REFUND, "100", manager)
    order.refresh_payments()
    assert order.refund_due == 0


def test_supplier_cancels_only_new(client):
    order = _order()
    client.force_login(order.supplier.user)
    client.post(reverse("orders:cancel", args=[order.pk]))
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED

    order2 = _order(user=order.supplier.user)
    services.change_status(order2, OrderStatus.CONFIRMED, StaffFactory())
    client.post(reverse("orders:cancel", args=[order2.pk]))
    order2.refresh_from_db()
    assert order2.status == OrderStatus.CONFIRMED


# --- Кто что видит -----------------------------------------------------------------------------


def test_supplier_page_has_no_dealer_price(client):
    order = _order(ListingFactory(price=Decimal("777.00")), quantity="1")  # наша 854,70
    client.force_login(order.supplier.user)
    html = client.get(reverse("orders:detail", args=[order.pk])).content.decode()
    assert "854,70" in html
    assert "777" not in html
    assert order.dealer.company_name not in html or not order.dealer.company_name


def test_dealer_page_has_no_client_price_or_client(client):
    order = _order(ListingFactory(price=Decimal("777.00")), quantity="1")
    order.supplier.user.phone = "+992 93 555 66 77"
    order.supplier.user.save()
    client.force_login(order.dealer.user)
    html = client.get(reverse("orders:dealer_detail", args=[order.pk])).content.decode()
    assert "777" in html
    for secret in ("854,70", order.supplier.user.email, "555 66 77", "Душанбе, Сино"):
        assert secret not in html


def test_foreign_orders_are_404(client):
    order = _order()
    client.force_login(verified_supplier())
    assert client.get(reverse("orders:detail", args=[order.pk])).status_code == 404
    client.force_login(verified_dealer_profile().user)
    assert client.get(reverse("orders:dealer_detail", args=[order.pk])).status_code == 404


def test_lists_show_only_own(client):
    mine = _order()
    _order()
    client.force_login(mine.supplier.user)
    assert [o.pk for o in client.get(reverse("orders:list")).context["page"]] == [mine.pk]
    client.force_login(mine.dealer.user)
    assert [o.pk for o in client.get(reverse("orders:dealer_list")).context["page"]] == [mine.pk]


# --- Админка менеджера -------------------------------------------------------------------------


def _admin_data(order, **extra):
    data = {
        "manager": "",
        "delivery_address": order.delivery_address,
        "desired_date": "",
        "quantity": str(order.quantity),
        "markup_percent": str(order.markup_percent),
        "client_price": str(order.client_price),
        "delivery_cost": str(order.delivery_cost),
        "prepayment_percent": str(order.prepayment_percent),
        "manager_note": "",
        "payments-TOTAL_FORMS": "1",
        "payments-INITIAL_FORMS": "0",
        "payments-MIN_NUM_FORMS": "0",
        "payments-MAX_NUM_FORMS": "1000",
        "payments-0-kind": "",
        "payments-0-amount": "",
        "payments-0-paid_at": "",
        "payments-0-note": "",
        "status_changes-TOTAL_FORMS": str(order.status_changes.count()),
        "status_changes-INITIAL_FORMS": str(order.status_changes.count()),
        "status_changes-MIN_NUM_FORMS": "0",
        "status_changes-MAX_NUM_FORMS": "1000",
    }
    for i, change in enumerate(order.status_changes.all()):
        data[f"status_changes-{i}-id"] = str(change.pk)
        data[f"status_changes-{i}-order"] = str(order.pk)
    data.update(extra)
    return data


def test_manager_edits_markup_delivery_and_adds_payment(client, manager):
    order = _order()
    url = reverse("admin:orders_order_change", args=[order.pk])
    client.force_login(manager)
    assert client.get(url).status_code == 200

    response = client.post(url, _admin_data(order, markup_percent="20", delivery_cost="50"))
    assert response.status_code == 302, response.context["adminform"].form.errors if response.context else ""
    order.refresh_from_db()
    assert order.client_price == Decimal("120.00")  # пересчиталась от новой наценки
    assert order.client_total == Decimal("1250.00")

    services.change_status(order, OrderStatus.CONFIRMED, manager)
    data = _admin_data(order, **{"payments-0-kind": "prepayment", "payments-0-amount": "375", "payments-0-paid_at": "2026-12-01"})
    response = client.post(url, data)
    assert response.status_code == 302
    payment = Payment.objects.get(order=order)
    assert payment.created_by == manager and payment.paid_at == date(2026, 12, 1)
    order.refresh_from_db()
    assert order.status == OrderStatus.PREPAID


def test_admin_rejects_overpayment(client, manager):
    order = _order()
    client.force_login(manager)
    url = reverse("admin:orders_order_change", args=[order.pk])
    data = _admin_data(order, **{"payments-0-kind": "balance", "payments-0-amount": "5000", "payments-0-paid_at": "2026-12-01"})
    response = client.post(url, data)
    assert response.status_code == 200  # форма с ошибкой
    assert not Payment.objects.exists()


def test_prices_locked_after_prepayment(client, manager):
    order = _order()
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    _pay(order, PaymentKind.PREPAYMENT, "330", manager)
    client.force_login(manager)
    url = reverse("admin:orders_order_change", args=[order.pk])
    client.post(url, _admin_data(order, markup_percent="50"))
    order.refresh_from_db()
    assert order.markup_percent == Decimal("10")


def test_admin_status_buttons(client, manager):
    order = _order()
    client.force_login(manager)
    page = client.get(reverse("admin:orders_order_change", args=[order.pk])).content.decode()
    status_url = reverse("admin:orders_order_status", args=[order.pk, "confirmed"])
    assert status_url in page
    client.post(status_url, {"comment": "Дилер подтвердил наличие"})
    order.refresh_from_db()
    assert order.status == OrderStatus.CONFIRMED
    assert order.status_changes.last().comment == "Дилер подтвердил наличие"


def test_manager_cannot_delete_orders_or_payments(manager):
    assert manager.has_perm("orders.change_order")
    assert manager.has_perm("orders.add_payment")
    assert not manager.has_perm("orders.delete_order")
    assert not manager.has_perm("orders.delete_payment")
    assert not manager.has_perm("orders.change_payment")


def test_non_staff_cannot_open_admin_summary(client):
    client.force_login(verified_supplier())
    response = client.get(reverse("admin:orders_order_summary"))
    assert response.status_code == 302  # на вход в админку


# --- Сводка -------------------------------------------------------------------------------------


def test_summary_numbers(client, manager):
    staff = StaffFactory()
    done = _order()                                  # 1100 клиенту, 1000 дилеру
    services.change_status(done, OrderStatus.CONFIRMED, staff)
    _pay(done, PaymentKind.PREPAYMENT, "330", staff)
    _pay(done, PaymentKind.DEALER, "400", staff)

    cancelled = _order()
    services.change_status(cancelled, OrderStatus.CONFIRMED, staff)
    _pay(cancelled, PaymentKind.PREPAYMENT, "50", staff)
    services.change_status(cancelled, OrderStatus.CANCELLED, staff, comment="отказ")

    today = timezone.localdate()
    s = build_summary(today.replace(day=1), today)
    assert s.orders_count == 2
    assert s.turnover == Decimal("1100.00")          # отменённый не входит
    assert s.margin == Decimal("100.00")
    assert s.cash_in == Decimal("380.00")
    assert s.paid_to_dealers == Decimal("400.00")
    assert s.client_debt == Decimal("770.00")
    assert s.dealer_debt == Decimal("600.00")
    assert s.refund_debt == Decimal("50.00")
    assert {o.pk for o in s.debtors} == {done.pk, cancelled.pk}

    client.force_login(manager)
    response = client.get(reverse("admin:orders_order_summary"))
    assert response.status_code == 200
    assert "770" in response.content.decode()


# --- Заказ по телефону (менеджер в админке) -------------------------------------------------------


def test_manager_creates_phone_order(client, manager):
    listing = ListingFactory(price=Decimal("100"), min_batch=Decimal("2"))
    supplier = verified_supplier().supplier_profile
    client.force_login(manager)
    url = reverse("admin:orders_order_add")
    form = client.get(url).context["form"]
    assert supplier in form.fields["supplier"].queryset

    data = {"supplier": supplier.pk, "listing": listing.pk, "quantity": "1", "delivery_address": "Душанбе"}
    response = client.post(url, data)
    assert response.status_code == 200 and "quantity" in response.context["form"].errors  # партия от 2

    data["quantity"] = "4"
    response = client.post(url, data)
    order = Order.objects.get()
    assert response["Location"] == reverse("admin:orders_order_change", args=[order.pk])
    assert order.source == "phone" and order.manager == manager
    assert order.client_price == Decimal("110.00") and order.prepayment_percent == Decimal("30")
    first = order.status_changes.get()
    assert first.changed_by == manager and first.comment == "Заказ по телефону"
    assert Notification.objects.filter(recipient=supplier.user, title__contains="Оформлен заказ").exists()


def test_phone_order_only_for_verified_supplier(supplier):
    with pytest.raises(services.OrderError):
        services.create_phone_order(StaffFactory(), supplier.supplier_profile, ListingFactory(),
                                    quantity=Decimal("1"), delivery_address="x")


def test_phone_order_form_hides_unverified_and_hidden(client, manager, supplier):
    hidden = ListingFactory(is_active=False)
    client.force_login(manager)
    form = client.get(reverse("admin:orders_order_add")).context["form"]
    assert supplier.supplier_profile not in form.fields["supplier"].queryset
    assert hidden not in form.fields["listing"].queryset


def test_dealer_cannot_open_phone_order_form(client, dealer):
    client.force_login(dealer)
    assert client.get(reverse("admin:orders_order_add")).status_code == 302  # не сотрудник → вход в админку
