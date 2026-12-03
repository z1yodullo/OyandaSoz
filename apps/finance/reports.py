"""
Отчёты суперадмина (право `panel.view_revenue`).

- Прибыль и убытки за период: наценка по заказам, отгруженным в периоде (первый переход «В доставке»,
  без отменённых) + доставка, оплаченная клиентами, − расходы кассы (доставка, прочие) за период.
- Движение денег: остаток всех касс на начало, приход/расход по основаниям, остаток на конец, в пути.
- Расходы по категориям.

Сторно учитываются как есть: обратная запись уменьшает сумму своего основания.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Min, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.orders.models import Order, OrderStatus, OrderStatusChange

from .models import EXPENSE_KINDS, CashEntry, CashTransfer, EntryKind, TransferStatus

ZERO = Decimal("0.00")


@dataclass
class PnL:
    date_from: date
    date_to: date
    orders: int = 0
    goods: Decimal = ZERO
    dealer: Decimal = ZERO
    delivery_income: Decimal = ZERO
    expenses: list = field(default_factory=list)  # [(категория, сумма)]
    claim_refunds: Decimal = ZERO  # уменьшение сумм клиентов по претензиям, решённым в периоде
    claim_deductions: Decimal = ZERO  # удержано с дилеров по тем же претензиям

    @property
    def margin(self) -> Decimal:
        return self.goods - self.dealer

    @property
    def expenses_total(self) -> Decimal:
        return sum((amount for _name, amount in self.expenses), ZERO)

    @property
    def profit(self) -> Decimal:
        return (self.margin + self.delivery_income - self.expenses_total
                - self.claim_refunds + self.claim_deductions)


def expenses_by_category(date_from, date_to) -> list[tuple[str, Decimal]]:
    rows = (CashEntry.objects.filter(kind__in=EXPENSE_KINDS, entry_date__gte=date_from, entry_date__lte=date_to)
            .values("kind", "category__name").annotate(total=Sum("amount")).order_by("category__name"))
    result = {}
    for r in rows:
        name = r["category__name"] or dict(EntryKind.choices)[r["kind"]]
        result[name] = result.get(name, ZERO) - r["total"]  # расходы в кассе со знаком «−»
    return sorted(((k, v) for k, v in result.items() if v), key=lambda x: -x[1])


def profit_and_loss(date_from: date, date_to: date) -> PnL:
    report = PnL(date_from=date_from, date_to=date_to)
    first_shipped = (OrderStatusChange.objects.filter(to_status=OrderStatus.DELIVERING)
                     .values("order_id").annotate(at=Min("created_at")))
    in_period = [r["order_id"] for r in first_shipped if date_from <= timezone.localdate(r["at"]) <= date_to]
    for order in Order.objects.filter(pk__in=in_period).exclude(status=OrderStatus.CANCELLED):
        report.orders += 1
        report.goods += order.goods_total
        report.dealer += order.dealer_goods
        report.delivery_income += order.delivery_cost
    report.expenses = expenses_by_category(date_from, date_to)
    from apps.claims.models import Claim

    claims = Claim.objects.filter(resolved_at__date__gte=date_from, resolved_at__date__lte=date_to).aggregate(
        refunds=Coalesce(Sum("refund_amount"), ZERO), deductions=Coalesce(Sum("dealer_deduction"), ZERO))
    report.claim_refunds, report.claim_deductions = claims["refunds"], claims["deductions"]
    return report


@dataclass
class CashFlow:
    opening: Decimal
    rows: list  # [(основание, приход, расход)]
    closing: Decimal
    in_transit: Decimal
    holders: list  # [(сотрудник, остаток)]


def cash_flow(date_from: date, date_to: date) -> CashFlow:
    entries = CashEntry.objects.all()
    opening = entries.filter(entry_date__lt=date_from).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
    period = entries.filter(entry_date__gte=date_from, entry_date__lte=date_to)
    labels = dict(EntryKind.choices)
    rows = []
    for kind in EntryKind.values:
        part = period.filter(kind=kind)
        income = part.filter(amount__gt=0).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
        outcome = -part.filter(amount__lt=0).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
        if income or outcome:
            rows.append((labels[kind], income, outcome))
    delta = period.aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
    in_transit = CashTransfer.objects.filter(status=TransferStatus.PENDING).aggregate(
        s=Coalesce(Sum("amount"), ZERO))["s"]
    holders = []
    for row in (entries.values("holder", "holder__first_name", "holder__last_name", "holder__email")
                .annotate(total=Sum("amount")).order_by("holder__first_name", "holder__email")):
        name = " ".join(x for x in (row["holder__first_name"], row["holder__last_name"]) if x) or row["holder__email"]
        holders.append((name, row["total"]))
    return CashFlow(opening=opening, rows=rows, closing=opening + delta, in_transit=in_transit, holders=holders)
