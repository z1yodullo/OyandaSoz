"""
Финансы (этап 2 новых модулей): неизменяемость записей, сторно, касса из платежей, защита от двойной
отправки, смены и расхождение, передачи наличных, дебиторка/кредиторка, акты сверки, P&L, права.
"""

from datetime import timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone
from freezegun import freeze_time

from apps.accounts.roles import MANAGER_GROUP
from apps.audit.models import AuditAction, AuditLog
from apps.core.models import PlatformSettings
from apps.finance import acts, debts, reports
from apps.finance import services as cash
from apps.finance.models import CashEntry, CashShift, CashTransfer, EntryKind, ExpenseCategory, TransferStatus
from apps.notifications.models import Notification
from apps.orders import services
from apps.orders.models import OrderStatus, Payment, PaymentKind

from .factories import ListingFactory, StaffFactory, verified_supplier

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = D("10")
    s.default_prepayment_percent = D("30")
    s.save()


@pytest.fixture
def category(db):
    return ExpenseCategory.objects.create(name="Транспорт")


def _order(manager=None, price="100", quantity="10"):
    """Заказ: клиенту 10 × 110 = 1100, предоплата 330, дилеру 1000."""
    supplier = verified_supplier()
    supplier.supplier_profile.company_name = "ООО Стройка"
    supplier.supplier_profile.save()
    listing = ListingFactory(price=D(price))
    listing.dealer.company_name = "ООО Тайный Склад"
    listing.dealer.save()
    order = services.create_order(supplier, listing, quantity=D(quantity), delivery_address="Душанбе, Сино")
    if manager:
        services.take_order(order, manager)
    return order


def _second_manager():
    user = StaffFactory()
    user.groups.add(Group.objects.get(name=MANAGER_GROUP))
    return user


def _delivered(manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    services.add_payment(order, PaymentKind.PREPAYMENT, D("330"), manager)
    order.refresh_from_db()
    services.change_status(order, OrderStatus.DELIVERING, manager)
    services.change_status(order, OrderStatus.DELIVERED, manager)
    order.refresh_from_db()
    return order


# --- Неизменяемость ---------------------------------------------------------------------------------


def test_cash_entries_and_payments_are_immutable(manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    payment = services.add_payment(order, PaymentKind.PREPAYMENT, D("100"), manager)
    entry = payment.cash_entry
    for obj in (entry, payment):
        obj.amount = D("1")
        with pytest.raises(PermissionDenied):
            obj.save()
        with pytest.raises(PermissionDenied):
            obj.delete()
    with pytest.raises(PermissionDenied):
        CashEntry.objects.filter(pk=entry.pk).update(amount=D("5"))
    with pytest.raises(PermissionDenied):
        CashEntry.objects.all().delete()
    with pytest.raises(PermissionDenied):
        Payment.objects.filter(pk=payment.pk).update(amount=D("5"))
    with pytest.raises(PermissionDenied):
        Payment.objects.all().delete()
    entry.refresh_from_db()
    assert entry.amount == D("100")


def test_payment_goes_to_cash_of_who_recorded_it(manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    services.add_payment(order, PaymentKind.PREPAYMENT, D("330"), manager, receipt_no="Р-15")
    services.add_payment(order, PaymentKind.DEALER, D("100"), manager)
    assert cash.balance(manager) == D("230")
    client_in = CashEntry.objects.get(kind=EntryKind.CLIENT_IN)
    assert (client_in.amount, client_in.receipt_no, client_in.order_id) == (D("330"), "Р-15", order.pk)
    assert CashEntry.objects.get(kind=EntryKind.DEALER).amount == D("-100")


def test_payment_idempotency(manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    key = cash.new_key()
    first = services.add_payment(order, PaymentKind.PREPAYMENT, D("100"), manager, idempotency_key=key)
    again = services.add_payment(order, PaymentKind.PREPAYMENT, D("100"), manager, idempotency_key=key)
    assert first.pk == again.pk
    assert Payment.objects.count() == 1 and CashEntry.objects.count() == 1


def test_panel_payment_double_submit_creates_one(client, manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    client.force_login(manager)
    data = {"kind": "prepayment", "amount": "100", "paid_at": timezone.localdate().isoformat(), "note": "",
            "receipt_no": "7", "idem": "same-key-123"}
    url = reverse("panel:order_payment", args=[order.pk])
    client.post(url, data)
    client.post(url, data)
    assert Payment.objects.count() == 1
    assert CashEntry.objects.get().receipt_no == "7"


# --- Сторно -------------------------------------------------------------------------------------------


def test_payment_reversal(manager):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    payment = services.add_payment(order, PaymentKind.PREPAYMENT, D("1000"), manager)
    reversal = services.reverse_payment(payment, manager, "ошибся на ноль")
    order.refresh_from_db()
    assert reversal.amount == D("-1000") and reversal.reverses == payment
    assert order.client_received == D("0") and cash.balance(manager) == D("0")
    assert reversal.cash_entry.reverses == payment.cash_entry
    with pytest.raises(services.OrderError):
        services.reverse_payment(payment, manager, "ещё раз")
    with pytest.raises(services.OrderError):
        services.reverse_payment(reversal, manager, "сторно сторно")
    assert AuditLog.objects.filter(action=AuditAction.PAYMENT_REVERSAL).exists()


def test_reversal_requires_reason_and_owner(manager, superuser):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    payment = services.add_payment(order, PaymentKind.PREPAYMENT, D("100"), manager)
    with pytest.raises(services.OrderError):
        services.reverse_payment(payment, manager, "  ")
    with pytest.raises(services.OrderError):
        services.reverse_payment(payment, _second_manager(), "чужой")
    reversal = services.reverse_payment(payment, superuser, "суперадмин исправляет")
    # сторно — в кассе того, кто принимал деньги
    assert reversal.cash_entry.holder == manager and cash.balance(manager) == D("0")


def test_manual_expense_and_reversal(manager, category):
    order = _order(manager)
    services.change_status(order, OrderStatus.CONFIRMED, manager)
    services.add_payment(order, PaymentKind.PREPAYMENT, D("300"), manager)
    entry = cash.add_entry(manager, kind=EntryKind.EXPENSE, amount=D("50"), category=category, receipt_no="12")
    assert entry.amount == D("-50") and cash.balance(manager) == D("250")
    with pytest.raises(cash.FinanceError):
        cash.add_entry(manager, kind=EntryKind.EXPENSE, amount=D("5000"), category=category)
    with pytest.raises(cash.FinanceError):
        cash.reverse_entry(_second_manager(), entry, "не моя")
    reversal = cash.reverse_entry(manager, entry, "ошибка")
    assert reversal.amount == D("50") and cash.balance(manager) == D("300")
    with pytest.raises(cash.FinanceError):
        cash.reverse_entry(manager, entry, "дважды")


def test_income_only_for_superadmin(manager, superuser):
    with pytest.raises(cash.FinanceError):
        cash.add_entry(manager, kind=EntryKind.INCOME, amount=D("100"))
    entry = cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("100"))
    assert cash.balance(superuser) == D("100") and entry.amount > 0


def test_manual_entry_idempotency(superuser):
    key = cash.new_key()
    a = cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("100"), key=key)
    b = cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("100"), key=key)
    assert a.pk == b.pk and cash.balance(superuser) == D("100")


# --- Смены --------------------------------------------------------------------------------------------


def test_shift_without_discrepancy(manager, superuser, django_capture_on_commit_callbacks):
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("500"))
    cash.create_transfer(superuser, manager, D("500"))
    cash.confirm_transfer(manager, CashTransfer.objects.get())
    shift = cash.open_cash_shift(manager)
    assert shift.opening_balance == D("500")
    with pytest.raises(cash.FinanceError):
        cash.open_cash_shift(manager)
    Notification.objects.all().delete()
    with django_capture_on_commit_callbacks(execute=True):
        closed = cash.close_cash_shift(manager, D("500"))
    assert (closed.expected_balance, closed.discrepancy) == (D("500"), D("0"))
    assert not Notification.objects.filter(recipient=superuser).exists()


def test_shift_discrepancy_notifies_superadmin(manager, superuser, django_capture_on_commit_callbacks):
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("500"))
    cash.create_transfer(superuser, manager, D("500"))
    cash.confirm_transfer(manager, CashTransfer.objects.get())
    cash.open_cash_shift(manager)
    with django_capture_on_commit_callbacks(execute=True):
        shift = cash.close_cash_shift(manager, D("470"), "не хватает")
    assert shift.discrepancy == D("-30")
    note = Notification.objects.get(recipient=superuser, title__startswith="Расхождение")
    assert "-30" in note.title
    shift.note = "правка"
    with pytest.raises(PermissionDenied):
        shift.save()  # закрытая смена неизменяема
    with pytest.raises(cash.FinanceError):
        cash.close_cash_shift(manager, D("1"))  # открытой смены нет


def test_entries_attach_to_open_shift(superuser):
    shift = cash.open_cash_shift(superuser)
    entry = cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("10"))
    assert entry.shift == shift


# --- Передачи -----------------------------------------------------------------------------------------


def test_transfer_in_transit_and_confirm(manager, superuser):
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("1000"))
    transfer = cash.create_transfer(superuser, manager, D("400"), "на доставку")
    assert cash.balance(superuser) == D("600") and cash.in_transit_from(superuser) == D("400")
    assert cash.balance(manager) == D("0")
    with pytest.raises(cash.FinanceError):
        cash.confirm_transfer(superuser, transfer)  # подтверждает только получатель
    cash.confirm_transfer(manager, transfer)
    assert cash.balance(manager) == D("400") and cash.in_transit_from(superuser) == D("0")
    with pytest.raises(cash.FinanceError):
        cash.confirm_transfer(manager, transfer)


def test_transfer_reject_and_cancel_return_money(manager, superuser):
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("1000"))
    t1 = cash.create_transfer(superuser, manager, D("400"))
    with pytest.raises(cash.FinanceError):
        cash.return_transfer(manager, t1, "")  # отказ — с причиной
    cash.return_transfer(manager, t1, "не получал")
    t2 = cash.create_transfer(superuser, manager, D("100"))
    with pytest.raises(cash.FinanceError):
        cash.return_transfer(_second_manager(), t2, "чужая")
    cash.return_transfer(superuser, t2)
    t1.refresh_from_db()
    t2.refresh_from_db()
    assert (t1.status, t2.status) == (TransferStatus.REJECTED, TransferStatus.CANCELLED)
    assert cash.balance(superuser) == D("1000") and cash.balance(manager) == D("0")


def test_transfer_checks(manager, superuser):
    with pytest.raises(cash.FinanceError):
        cash.create_transfer(manager, superuser, D("10"))  # нет денег
    with pytest.raises(cash.FinanceError):
        cash.create_transfer(superuser, superuser, D("10"))
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("100"))
    key = cash.new_key()
    cash.create_transfer(superuser, manager, D("10"), key=key)
    cash.create_transfer(superuser, manager, D("10"), key=key)
    assert CashTransfer.objects.count() == 1


# --- Дебиторка и кредиторка ---------------------------------------------------------------------------


def test_receivables_prepayment_overdue(manager):
    with freeze_time(timezone.now() - timedelta(days=10)):
        order = _order(manager)
        services.change_status(order, OrderStatus.CONFIRMED, manager)
    [row] = debts.receivables(manager)
    assert row.due == D("1100") and row.overdue == D("330") and row.overdue_days == 7
    # чужой менеджер этого заказа не видит
    assert debts.receivables(_second_manager()) == []


def test_receivables_after_delivery_and_payables(manager):
    order = _delivered(manager)
    [row] = debts.receivables(manager)
    assert row.due == D("770") and row.overdue == D("0")
    assert row.due_date == timezone.localdate() + timedelta(days=3)
    with freeze_time(timezone.now() + timedelta(days=5)):
        [late] = debts.receivables(manager)
        assert late.overdue == D("770") and late.overdue_days == 2
    [payable] = debts.payables(manager)
    assert payable.due == D("1000") and payable.order == order
    services.add_payment(order, PaymentKind.DEALER, D("1000"), manager)
    assert debts.payables(manager) == []


# --- Акты сверки --------------------------------------------------------------------------------------


def test_client_act(manager):
    order = _delivered(manager)
    today = timezone.localdate()
    act = acts.build_act("client", order.supplier, today, today, manager)
    assert act.opening == D("0")
    assert act.debit_total == D("1100") and act.credit_total == D("330")
    assert act.closing == D("770") and "Задолженность клиента" in act.closing_text
    later = acts.build_act("client", order.supplier, today + timedelta(days=1), today + timedelta(days=2), manager)
    assert later.opening == D("770") and later.lines == []


def test_dealer_act(manager):
    order = _delivered(manager)
    services.add_payment(order, PaymentKind.DEALER, D("400"), manager)
    today = timezone.localdate()
    act = acts.build_act("dealer", order.dealer, today, today, manager)
    assert act.credit_total == D("1000") and act.debit_total == D("400") and act.closing == D("600")


def test_act_exports_hide_other_party(client, manager):
    order = _delivered(manager)
    client.force_login(manager)
    today = timezone.localdate().isoformat()
    base = {"date_from": today, "date_to": today}
    # смотрим только сам акт (в форме выбора сотрудник видит списки клиентов и дилеров — это нормально)
    html = client.get(reverse("panel:finance_acts"), {**base, "party": "client", "client": order.supplier.pk}
                      ).content.decode().split('id="act-title"')[1]
    assert "1 100" in html and "Тайный" not in html and "1 000" not in html
    xlsx = client.get(reverse("panel:finance_acts"),
                      {**base, "party": "client", "client": order.supplier.pk, "format": "xlsx"})
    from openpyxl import load_workbook

    text = " ".join(str(c.value) for row in load_workbook(BytesIO(xlsx.content)).active.iter_rows() for c in row)
    assert "Тайный" not in text and "1100" in text
    pdf = client.get(reverse("panel:finance_acts"), {**base, "party": "dealer", "dealer": order.dealer.pk,
                                                    "format": "pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    dealer_html = client.get(reverse("panel:finance_acts"), {**base, "party": "dealer", "dealer": order.dealer.pk}
                             ).content.decode().split('id="act-title"')[1]
    assert "Стройка" not in dealer_html and "1 100" not in dealer_html and "1 000" in dealer_html
    assert AuditLog.objects.filter(action=AuditAction.ACT_EXPORT).count() == 2


def test_act_only_own_orders_for_manager(client, manager):
    order = _delivered(manager)
    other = _second_manager()
    client.force_login(other)
    today = timezone.localdate().isoformat()
    response = client.get(reverse("panel:finance_acts"), {"party": "client", "client": order.supplier.pk,
                                                         "date_from": today, "date_to": today})
    assert response.context["act"] is None  # клиента нет в списке чужого менеджера → ошибка формы


# --- Отчёты и права -----------------------------------------------------------------------------------


def test_profit_and_loss(manager, superuser, category):
    order = _delivered(manager)
    cash.add_entry(manager, kind=EntryKind.EXPENSE, amount=D("30"), category=category)
    cash.add_entry(manager, kind=EntryKind.DELIVERY, amount=D("20"), order=order)
    today = timezone.localdate()
    pnl = reports.profit_and_loss(today, today)
    assert (pnl.orders, pnl.margin, pnl.expenses_total) == (1, D("100"), D("50"))
    assert pnl.profit == D("50")
    flow = reports.cash_flow(today, today)
    assert flow.opening == D("0") and flow.closing == D("280")


def test_cash_permissions(client, manager, superuser, moderator):
    other = _second_manager()
    client.force_login(manager)
    assert client.get(reverse("panel:finance_cash")).status_code == 200
    assert client.get(reverse("panel:finance_cash"), {"holder": other.pk}).status_code == 403
    assert client.get(reverse("panel:finance_reports")).status_code == 403
    client.force_login(superuser)
    assert client.get(reverse("panel:finance_cash"), {"holder": manager.pk}).status_code == 200
    assert client.get(reverse("panel:finance_reports")).status_code == 200
    # чужую кассу суперадмин смотрит, но операции в ней не проводит
    assert client.post(reverse("panel:finance_cash") + f"?holder={manager.pk}", {"action": "open"}).status_code == 403
    client.force_login(moderator)
    assert client.get(reverse("panel:finance_cash")).status_code == 403


def test_cash_page_records_expense(client, manager, superuser, category):
    cash.add_entry(superuser, kind=EntryKind.INCOME, amount=D("100"))
    cash.confirm_transfer(manager, cash.create_transfer(superuser, manager, D("100")))
    client.force_login(manager)
    data = {"action": "entry", "kind": "expense", "amount": "25", "category": category.pk,
            "entry_date": timezone.localdate().isoformat(), "receipt_no": "R1", "idem": "k-1"}
    client.post(reverse("panel:finance_cash"), data)
    client.post(reverse("panel:finance_cash"), data)  # двойная отправка
    assert cash.balance(manager) == D("75")
    assert CashEntry.objects.filter(kind=EntryKind.EXPENSE).count() == 1


def test_shift_close_through_panel(client, manager):
    client.force_login(manager)
    client.post(reverse("panel:finance_cash"), {"action": "open"})
    assert CashShift.objects.filter(holder=manager, closed_at__isnull=True).exists()
    client.post(reverse("panel:finance_cash"), {"action": "close", "actual": "0"})
    assert CashShift.objects.get(holder=manager).discrepancy == D("0")
