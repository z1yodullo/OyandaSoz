"""
Этап 3 панели: заказы (список, фильтры, «Мои заказы», карточка, взять в работу, следующий шаг, условия,
платежи, заказ по телефону) и финансы (сверка, доход только суперадмину, Excel, журнал).
"""

from decimal import Decimal
from io import BytesIO

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditAction, AuditLog
from apps.core.models import PlatformSettings
from apps.notifications.models import Notification
from apps.orders import services
from apps.orders.models import Order, OrderStatus, PaymentKind

from .factories import ListingFactory, StaffFactory, verified_supplier

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.default_prepayment_percent = Decimal("30")
    s.save()


def _order(quantity="10", price="100", user=None):
    return services.create_order(
        user or verified_supplier(), ListingFactory(price=Decimal(price)), quantity=Decimal(quantity),
        delivery_address="Душанбе, Сино",
    )


def _post(client, name, order, data=None):
    return client.post(reverse(f"panel:{name}", args=[order.pk]), data or {})


# --- Доступ -------------------------------------------------------------------------------------


def test_orders_section_access(client, manager, moderator, superuser):
    order = _order()
    for user, code in ((manager, 200), (superuser, 200), (moderator, 403)):
        client.force_login(user)
        assert client.get(reverse("panel:orders")).status_code == code
        assert client.get(reverse("panel:order_detail", args=[order.pk])).status_code == code
        assert client.get(reverse("panel:finance")).status_code == code
    client.force_login(moderator)
    assert _post(client, "order_take", order).status_code == 403
    assert _post(client, "order_status", order, {"status": "confirmed"}).status_code == 403


def test_team_notification_links_to_panel(manager):
    order = _order()
    note = Notification.objects.filter(recipient=manager).latest("pk")
    assert note.url == reverse("panel:order_detail", args=[order.pk])


# --- Список -------------------------------------------------------------------------------------


def test_list_filters_my_orders_and_search(client, manager):
    mine = _order()
    other = _order(price="200")
    Order.objects.filter(pk=mine.pk).update(manager=manager)
    client.force_login(manager)

    html = client.get(reverse("panel:orders"), {"manager": "me"}).content.decode()
    assert mine.number in html and other.number not in html
    # фильтр запомнился
    html = client.get(reverse("panel:orders")).content.decode()
    assert mine.number in html and other.number not in html

    html = client.get(reverse("panel:orders"), {"reset": "1"}).content.decode()
    assert mine.number in html and other.number in html

    html = client.get(reverse("panel:orders"), {"q": other.number}).content.decode()  # «№000041»
    assert other.number in html and mine.number not in html
    phone = other.supplier.user
    phone.phone = "+992 93 555-66-77"
    phone.save()
    html = client.get(reverse("panel:orders"), {"q": "93 555 66"}).content.decode()
    assert other.number in html and mine.number not in html


def test_list_sort_by_total_and_manager_column(client, manager):
    small = _order(quantity="1")
    big = _order(quantity="50")
    Order.objects.filter(pk=big.pk).update(manager=manager)
    client.force_login(manager)
    html = client.get(reverse("panel:orders"), {"sort": "-total", "reset": ""}).content.decode()
    assert html.index(big.number) < html.index(small.number)
    html = client.get(reverse("panel:orders"), {"sort": "total"}).content.decode()
    assert html.index(small.number) < html.index(big.number)
    assert "Менеджер" in html and (manager.get_full_name() or manager.email) in html


def test_list_mobile_cards_and_empty_state(client, manager):
    client.force_login(manager)
    html = client.get(reverse("panel:orders"), {"status": "completed"}).content.decode()
    assert "Заказов не найдено" in html
    _order()
    html = client.get(reverse("panel:orders"), {"reset": "1"}).content.decode()
    assert "lg:hidden" in html and "<table" in html  # карточки на телефоне, таблица на компьютере


# --- Карточка и действия ------------------------------------------------------------------------


def test_detail_shows_everything_for_manager(client, manager):
    order = _order()
    client.force_login(manager)
    html = client.get(reverse("panel:order_detail", args=[order.pk])).content.decode()
    for text in ("Клиент", "Дилер", "Цена дилера", "Наша цена", "Доставка", "Предоплата", "История",
                 "Чат с клиентом", order.supplier.user.email, order.dealer.user.email,
                 "Связались, условия согласованы", "Взять в работу"):
        assert text in html, text
    assert 'data-confirm-reason="comment"' in html  # отмена — только с причиной


def test_take_order_and_reassign_rules(client, manager):
    order = _order()
    client.force_login(manager)
    _post(client, "order_take", order)
    order.refresh_from_db()
    assert order.manager == manager
    assert AuditLog.objects.filter(action=AuditAction.ORDER_ASSIGNED, object_id=str(order.pk)).exists()

    other = StaffFactory()
    other.groups.set(manager.groups.all())
    client.force_login(other)
    _post(client, "order_take", order)
    order.refresh_from_db()
    assert order.manager == manager  # чужой заказ обычный менеджер не забирает


def test_next_steps_and_blocking_rules(client, manager):
    order = _order()  # 10 × 110 = 1100, предоплата 30% = 330
    client.force_login(manager)
    _post(client, "order_status", order, {"status": "confirmed"})
    order.refresh_from_db()
    assert order.status == OrderStatus.CONFIRMED and order.manager == manager

    html = client.get(reverse("panel:order_detail", args=[order.pk])).content.decode()
    assert "Сначала запишите предоплату" in html  # кнопка «Предоплата получена» заблокирована

    # платёж предоплаты → статус сам переходит дальше
    _post(client, "order_payment", order, {"kind": "prepayment", "amount": "330", "paid_at": timezone.localdate()})
    order.refresh_from_db()
    assert order.status == OrderStatus.PREPAID

    _post(client, "order_status", order, {"status": "delivering"})
    _post(client, "order_status", order, {"status": "delivered"})
    _post(client, "order_status", order, {"status": "completed"})
    order.refresh_from_db()
    assert order.status == OrderStatus.DELIVERED  # завершить нельзя, пока клиент должен 770


def test_cancel_requires_reason(client, manager):
    order = _order()
    client.force_login(manager)
    _post(client, "order_status", order, {"status": "cancelled", "comment": ""})
    order.refresh_from_db()
    assert order.status == OrderStatus.NEW
    _post(client, "order_status", order, {"status": "cancelled", "comment": "Клиент передумал"})
    order.refresh_from_db()
    assert order.status == OrderStatus.NEW  # без «чья вина» — нельзя
    _post(client, "order_status", order, {"status": "cancelled", "comment": "Клиент передумал", "cancel_fault": "client"})
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED and order.cancel_fault == "client"
    assert order.status_changes.last().comment == "Клиент передумал"


def test_terms_markup_or_price_recalculated_and_locked(client, manager):
    order = _order()  # цена дилера 100, наценка 10% → 110
    client.force_login(manager)
    data = {"quantity": "10", "markup_percent": "20", "client_price": "110", "delivery_cost": "50",
            "prepayment_percent": "50"}
    _post(client, "order_terms", order, data)
    order.refresh_from_db()
    assert order.client_price == Decimal("120.00") and order.delivery_cost == Decimal("50")
    assert AuditLog.objects.filter(action=AuditAction.ORDER_EDITED, object_id=str(order.pk)).exists()

    data = {**data, "markup_percent": "20", "client_price": "150"}
    _post(client, "order_terms", order, data)
    order.refresh_from_db()
    assert order.markup_percent == Decimal("50.00")

    # после предоплаты условия заблокированы
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.PREPAID)
    response = _post(client, "order_terms", order, {**data, "delivery_cost": "999"})
    assert response.status_code == 400
    order.refresh_from_db()
    assert order.delivery_cost == Decimal("50")


def test_payment_validation_shown(client, manager):
    order = _order()
    client.force_login(manager)
    response = _post(client, "order_payment", order,
                     {"kind": PaymentKind.BALANCE, "amount": "999999", "paid_at": timezone.localdate()})
    assert response.status_code == 400 and "Переплата" in response.content.decode()
    assert not order.payments.exists()


def test_note_saved(client, manager):
    order = _order()
    client.force_login(manager)
    _post(client, "order_note", order, {"manager_note": "Перезвонить после обеда"})
    order.refresh_from_db()
    assert order.manager_note == "Перезвонить после обеда"


def test_phone_order(client, manager):
    supplier = verified_supplier().supplier_profile
    listing = ListingFactory(price=Decimal("100"))
    client.force_login(manager)
    assert client.get(reverse("panel:order_phone")).status_code == 200
    response = client.post(reverse("panel:order_phone"), {
        "supplier": supplier.pk, "listing": listing.pk, "quantity": "5", "delivery_address": "Душанбе",
    })
    order = Order.objects.get()
    assert response.status_code == 302 and response["Location"] == reverse("panel:order_detail", args=[order.pk])
    assert order.source == "phone" and order.manager == manager


# --- Финансы ------------------------------------------------------------------------------------


def _paid_order(staff):
    order = _order()
    services.change_status(order, OrderStatus.CONFIRMED, staff)
    services.add_payment(order, PaymentKind.PREPAYMENT, Decimal("330"), staff)
    services.add_payment(order, PaymentKind.DEALER, Decimal("100"), staff)
    return order


def test_finance_reconciliation_and_revenue_visibility(client, manager, superuser):
    _paid_order(manager)
    client.force_login(manager)
    response = client.get(reverse("panel:finance"), {"reset": "1"})
    html = response.content.decode()
    assert "Сверка: кто сколько принял" in html and "Долги на сегодня" in html
    assert response.context["totals"]["on_hand"] == Decimal("230.00")  # на руках: 330 − 100
    assert "Доход за период" not in html and "Наша наценка" not in html  # доход — только суперадмину

    client.force_login(superuser)
    html = client.get(reverse("panel:finance"), {"reset": "1"}).content.decode()
    assert "Доход за период" in html and "Наша наценка" in html


def test_finance_reconciliation_numbers(manager):
    from apps.panel.finance import reconciliation

    _paid_order(manager)
    today = timezone.localdate()
    [row] = reconciliation(today, today)
    assert (row.received, row.to_dealers, row.on_hand, row.count) == (
        Decimal("330.00"), Decimal("100.00"), Decimal("230.00"), 2
    )


def test_finance_excel_export(client, manager, superuser):
    from openpyxl import load_workbook

    _paid_order(manager)
    client.force_login(manager)
    response = client.get(reverse("panel:finance_export"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/vnd.openxmlformats")
    wb = load_workbook(BytesIO(response.content))
    assert wb.sheetnames == ["Платежи", "Сверка", "Долги"]  # без листа «Доход»
    assert wb["Платежи"].max_row == 4  # период + заголовок + 2 платежа
    assert AuditLog.objects.filter(action=AuditAction.EXPORT, actor=manager).exists()

    client.force_login(superuser)
    wb = load_workbook(BytesIO(client.get(reverse("panel:finance_export")).content))
    assert "Доход" in wb.sheetnames


def test_moderator_cannot_export(client, moderator):
    client.force_login(moderator)
    assert client.get(reverse("panel:finance_export")).status_code == 403
