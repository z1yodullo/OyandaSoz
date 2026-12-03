"""
Сводка: заказы за период, движение наличных, долги.

- Оборот, наценка, доставка — по заказам, СОЗДАННЫМ в периоде (без отменённых).
- Наличные — по платежам с датой в периоде (касса).
- Долги — на сегодня по всем незавершённым заказам, плюс возвраты по отменённым.
Всё считается в базе одним-двумя запросами (суммы платежей — подзапросами, без перебора заказов в Python),
поэтому сводка не замедляется с ростом числа заказов. Округление как в модели: ROUND(…, 2) по каждой строке.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Count, DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest, Round

from .models import CLIENT_IN_KINDS, ZERO, Order, OrderStatus, Payment, PaymentKind

MONEY = DecimalField(max_digits=14, decimal_places=2)


@dataclass
class Summary:
    date_from: object
    date_to: object
    status_counts: list = field(default_factory=list)
    orders_count: int = 0
    turnover: Decimal = ZERO          # сумма клиентам (товар + доставка)
    goods_total: Decimal = ZERO
    delivery_total: Decimal = ZERO
    dealer_total: Decimal = ZERO
    margin: Decimal = ZERO            # наша наценка по товару
    cash_in: Decimal = ZERO           # получено от клиентов
    refunds: Decimal = ZERO
    paid_to_dealers: Decimal = ZERO
    client_debt: Decimal = ZERO       # клиенты должны нам (сейчас)
    dealer_debt: Decimal = ZERO       # мы должны дилерам (сейчас)
    refund_debt: Decimal = ZERO       # вернуть клиентам по отменённым
    debtors: list = field(default_factory=list)

    @property
    def net_cash(self) -> Decimal:
        return self.cash_in - self.refunds - self.paid_to_dealers


def _goods():
    return Round(F("client_price") * F("quantity"), 2, output_field=MONEY)


def _dealer_goods():
    return Round(F("dealer_price") * F("quantity"), 2, output_field=MONEY)


def _paid(kinds):
    """Сумма платежей заказа нужных видов — подзапросом (по нему можно и фильтровать, и суммировать)."""
    sums = (
        Payment.objects.filter(order=OuterRef("pk"), kind__in=kinds)
        .order_by()
        .values("order")
        .annotate(s=Sum("amount"))
        .values("s")
    )
    return Coalesce(Subquery(sums, output_field=MONEY), Value(ZERO), output_field=MONEY)


def with_debts(qs):
    """Аннотации долгов по заказу (как свойства client_due / dealer_due / refund_due модели)."""
    zero = Value(ZERO, output_field=MONEY)
    client_paid = F("paid_in_value") - F("paid_refund_value")
    return qs.annotate(
        paid_in_value=_paid(CLIENT_IN_KINDS),
        paid_refund_value=_paid([PaymentKind.REFUND]),
        paid_dealer_value=_paid([PaymentKind.DEALER]),
    ).annotate(
        client_due_value=Greatest(_goods() + F("delivery_cost") - F("client_credit") - client_paid, zero,
                                  output_field=MONEY),
        dealer_due_value=Greatest(_dealer_goods() - F("dealer_credit") - F("paid_dealer_value"), zero,
                                  output_field=MONEY),
        refund_due_value=Greatest(client_paid, zero, output_field=MONEY),
    )


def build_summary(date_from, date_to) -> Summary:
    s = Summary(date_from=date_from, date_to=date_to)
    period = Order.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)

    labels = dict(OrderStatus.choices)
    counts = {row["status"]: row["n"] for row in period.order_by().values("status").annotate(n=Count("id"))}
    s.status_counts = [(labels[code], counts.get(code, 0)) for code in OrderStatus.values]
    s.orders_count = sum(counts.values())

    totals = period.exclude(status=OrderStatus.CANCELLED).aggregate(
        goods=Coalesce(Sum(_goods()), Value(ZERO), output_field=MONEY),
        delivery=Coalesce(Sum("delivery_cost"), Value(ZERO), output_field=MONEY),
        dealer=Coalesce(Sum(_dealer_goods()), Value(ZERO), output_field=MONEY),
    )
    s.goods_total, s.delivery_total, s.dealer_total = totals["goods"], totals["delivery"], totals["dealer"]
    s.turnover = s.goods_total + s.delivery_total
    s.margin = s.goods_total - s.dealer_total

    sums = {
        row["kind"]: row["total"]
        for row in Payment.objects.filter(paid_at__gte=date_from, paid_at__lte=date_to)
        .order_by()
        .values("kind")
        .annotate(total=Sum("amount"))
    }
    s.cash_in = sums.get(PaymentKind.PREPAYMENT, ZERO) + sums.get(PaymentKind.BALANCE, ZERO)
    s.refunds = sums.get(PaymentKind.REFUND, ZERO)
    s.paid_to_dealers = sums.get(PaymentKind.DEALER, ZERO)

    open_orders = with_debts(Order.objects.exclude(status=OrderStatus.COMPLETED))
    cancelled = Q(status=OrderStatus.CANCELLED)
    debts = open_orders.aggregate(
        client=Coalesce(Sum("client_due_value", filter=~cancelled), Value(ZERO), output_field=MONEY),
        dealer=Coalesce(Sum("dealer_due_value", filter=~cancelled), Value(ZERO), output_field=MONEY),
        refund=Coalesce(Sum("refund_due_value", filter=cancelled), Value(ZERO), output_field=MONEY),
    )
    s.client_debt, s.dealer_debt, s.refund_debt = debts["client"], debts["dealer"], debts["refund"]
    s.debtors = list(
        open_orders.filter(
            (~cancelled & (Q(client_due_value__gt=0) | Q(dealer_due_value__gt=0)))
            | (cancelled & Q(refund_due_value__gt=0))
        )
        .with_payments()
        .select_related("supplier__user", "dealer")
        .order_by("-created_at")
    )
    return s
