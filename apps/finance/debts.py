"""
Дебиторка (клиенты должны нам) и кредиторка (мы должны дилерам за отгруженный товар).

Сроки (`FinanceSettings`): предоплата — N дней после согласования (первый переход в «Согласован»),
остаток — M дней после доставки (первый переход в «Доставлен»). До доставки остаток ещё не наступил.
Менеджер видит только свои заказы (`Order.manager`), все — с правом `panel.view_all_cash`.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Min
from django.utils import timezone

from apps.orders.models import Order, OrderStatus, OrderStatusChange

from .models import FinanceSettings
from .services import can_view_all_cash

ZERO = Decimal("0.00")
SHIPPED = (OrderStatus.DELIVERING, OrderStatus.DELIVERED, OrderStatus.COMPLETED)


def status_dates(order_ids, status) -> dict[int, date]:
    """Дата ПЕРВОГО перехода заказов в статус (по истории статусов)."""
    rows = (OrderStatusChange.objects.filter(order_id__in=order_ids, to_status=status)
            .values("order_id").annotate(at=Min("created_at")))
    return {r["order_id"]: timezone.localdate(r["at"]) for r in rows}


def scoped_orders(user):
    qs = Order.objects.all()
    return qs if can_view_all_cash(user) else qs.filter(manager=user)


@dataclass
class Receivable:
    order: Order
    due: Decimal  # всего должен по заказу
    due_date: date | None  # ближайший наступивший или будущий срок; None — остаток после доставки
    overdue: Decimal = ZERO  # из них просрочено
    overdue_days: int = 0


@dataclass
class DebtGroup:
    """Итог по контрагенту: снабженцу или дилеру."""

    name: str
    rows: list = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((r.due for r in self.rows), ZERO)

    @property
    def overdue(self) -> Decimal:
        return sum((getattr(r, "overdue", ZERO) for r in self.rows), ZERO)


def receivables(user, today: date | None = None) -> list[Receivable]:
    today = today or timezone.localdate()
    settings = FinanceSettings.load()
    orders = list(
        scoped_orders(user).exclude(status__in=[OrderStatus.NEW, OrderStatus.CANCELLED]).with_payments()
        .select_related("supplier__user", "manager").order_by("created_at")
    )
    orders = [o for o in orders if o.client_due > 0]
    ids = [o.pk for o in orders]
    confirmed, delivered = status_dates(ids, OrderStatus.CONFIRMED), status_dates(ids, OrderStatus.DELIVERED)
    result = []
    for order in orders:
        row = Receivable(order=order, due=order.client_due, due_date=None)
        if order.pk in delivered:
            row.due_date = delivered[order.pk] + timedelta(days=settings.balance_days)
            if today > row.due_date:
                row.overdue = row.due
        elif order.pk in confirmed and order.prepayment_due > 0:
            row.due_date = confirmed[order.pk] + timedelta(days=settings.prepayment_days)
            if today > row.due_date:
                row.overdue = order.prepayment_due
        if row.overdue:
            row.overdue_days = (today - row.due_date).days
        result.append(row)
    result.sort(key=lambda r: (-r.overdue_days, r.due_date or date.max))
    return result


def group_receivables(rows: list[Receivable]) -> list[DebtGroup]:
    groups = {}
    for row in rows:
        supplier = row.order.supplier
        name = supplier.company_name or supplier.user.get_full_name() or supplier.user.email
        groups.setdefault(supplier.pk, DebtGroup(name=name)).rows.append(row)
    return sorted(groups.values(), key=lambda g: (-g.overdue, -g.total))


@dataclass
class Payable:
    order: Order
    due: Decimal
    shipped_on: date | None


def payables(user) -> list[Payable]:
    """Мы должны дилерам: заказы в доставке и позже, по которым выплачено меньше суммы дилеру."""
    orders = list(
        scoped_orders(user).filter(status__in=SHIPPED).with_payments()
        .select_related("dealer__user", "manager").order_by("created_at")
    )
    orders = [o for o in orders if o.dealer_due > 0]
    shipped = status_dates([o.pk for o in orders], OrderStatus.DELIVERING)
    return [Payable(order=o, due=o.dealer_due, shipped_on=shipped.get(o.pk)) for o in orders]


def group_payables(rows: list[Payable]) -> list[DebtGroup]:
    groups = {}
    for row in rows:
        dealer = row.order.dealer
        groups.setdefault(dealer.pk, DebtGroup(name=str(dealer))).rows.append(row)
    return sorted(groups.values(), key=lambda g: -g.total)
