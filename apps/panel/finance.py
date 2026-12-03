"""
Финансы панели: платежи наличными за период, сверка «кто сколько принял», долги, выгрузка в Excel.

Сверка — по сотруднику, который записал платёж (`Payment.created_by`): получил от клиентов,
вернул клиентам, отдал дилерам → «на руках» = получил − вернул − отдал.
Доход и наценка за период (`orders.reports.build_summary`) — только с правом `panel.view_revenue`.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.orders.models import CLIENT_IN_KINDS, ZERO, Payment, PaymentKind
from apps.orders.reports import build_summary

MONEY = DecimalField(max_digits=14, decimal_places=2)


def default_period() -> tuple[date, date]:
    today = timezone.localdate()
    return today.replace(day=1), today


def payments_in_period(date_from, date_to, user=None):
    """Платежи за период. Менеджер (без `panel.view_all_cash`) — только записанные им самим."""
    qs = Payment.objects.filter(paid_at__gte=date_from, paid_at__lte=date_to).select_related(
        "order__supplier__user", "created_by"
    )
    if user is not None and not user.has_perm("panel.view_all_cash"):
        qs = qs.filter(created_by=user)
    return qs


def own_debtors(user, debtors):
    """Долги: менеджеру — только по его заказам."""
    if user.has_perm("panel.view_all_cash"):
        return debtors
    return [o for o in debtors if o.manager_id == user.pk]


def _sum(kinds):
    return Coalesce(Sum("amount", filter=Q(kind__in=kinds)), Value(ZERO), output_field=MONEY)


@dataclass
class CashierRow:
    name: str
    email: str
    received: Decimal
    refunded: Decimal
    to_dealers: Decimal
    count: int

    @property
    def on_hand(self) -> Decimal:
        return self.received - self.refunded - self.to_dealers


def reconciliation(date_from, date_to, user=None) -> list[CashierRow]:
    rows = (
        payments_in_period(date_from, date_to, user)
        .values("created_by", "created_by__first_name", "created_by__last_name", "created_by__email")
        .annotate(
            received=_sum(CLIENT_IN_KINDS),
            refunded=_sum([PaymentKind.REFUND]),
            to_dealers=_sum([PaymentKind.DEALER]),
            count=Count("pk"),
        )
        .order_by("created_by__first_name", "created_by__email")
    )
    result = []
    for r in rows:
        name = " ".join(x for x in (r["created_by__first_name"], r["created_by__last_name"]) if x)
        result.append(
            CashierRow(
                name=name or r["created_by__email"] or _("не указан"),
                email=r["created_by__email"] or "",
                received=r["received"],
                refunded=r["refunded"],
                to_dealers=r["to_dealers"],
                count=r["count"],
            )
        )
    return result


def totals(rows: list[CashierRow]) -> dict:
    return {
        "received": sum((r.received for r in rows), ZERO),
        "refunded": sum((r.refunded for r in rows), ZERO),
        "to_dealers": sum((r.to_dealers for r in rows), ZERO),
        "on_hand": sum((r.on_hand for r in rows), ZERO),
    }


# --- Excel -------------------------------------------------------------------------------------


def build_xlsx(user, date_from, date_to, payments) -> bytes:
    """Книга Excel: платежи, сверка, долги; лист «Доход» — только с правом panel.view_revenue."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    bold = Font(bold=True)
    money_fmt = "# ##0.00"

    def sheet(ws, title, header, rows, money_cols=()):
        ws.title = title
        ws.append(header)
        for cell in ws[1]:
            cell.font = bold
        for row in rows:
            ws.append(row)
        for col in money_cols:
            for cell in ws.iter_cols(min_col=col, max_col=col, min_row=2):
                for c in cell:
                    c.number_format = money_fmt
        for i, _h in enumerate(header, start=1):
            ws.column_dimensions[get_column_letter(i)].width = 20
        ws.freeze_panes = "A2"

    payments_ws = wb.active
    sheet(
        payments_ws,
        _("Платежи"),
        [_("Дата"), _("Заказ"), _("Клиент"), _("Тип"), _("Сумма, сом."), _("Кто записал"), _("Примечание")],
        [
            [
                p.paid_at, p.order.number, p.order.supplier.user.get_full_name() or p.order.supplier.user.email,
                p.get_kind_display(), p.amount, p.created_by.email if p.created_by else "", p.note,
            ]
            for p in payments
        ],
        money_cols=(5,),
    )
    rows = reconciliation(date_from, date_to, user)
    sheet(
        wb.create_sheet(),
        _("Сверка"),
        [_("Сотрудник"), _("Email"), _("Получено от клиентов"), _("Возвращено"), _("Отдано дилерам"),
         _("На руках"), _("Платежей")],
        [[r.name, r.email, r.received, r.refunded, r.to_dealers, r.on_hand, r.count] for r in rows],
        money_cols=(3, 4, 5, 6),
    )
    summary = build_summary(date_from, date_to)
    sheet(
        wb.create_sheet(),
        _("Долги"),
        [_("Заказ"), _("Статус"), _("Клиент должен"), _("Должны дилеру"), _("Вернуть клиенту")],
        [[o.number, o.get_status_display(), o.client_due, o.dealer_due, o.refund_due]
         for o in own_debtors(user, summary.debtors)],
        money_cols=(3, 4, 5),
    )
    if user.has_perm("panel.view_revenue"):
        sheet(
            wb.create_sheet(),
            _("Доход"),
            [_("Показатель"), _("Сумма, сом.")],
            [
                [_("Заказов за период"), summary.orders_count],
                [_("Оборот (товар + доставка)"), summary.turnover],
                [_("Сумма дилерам"), summary.dealer_total],
                [_("Наша наценка"), summary.margin],
                [_("Доставка"), summary.delivery_total],
            ],
            money_cols=(2,),
        )
    payments_ws.insert_rows(1)
    payments_ws["A1"] = _("Период: %(a)s — %(b)s") % {
        "a": date_from.strftime("%d.%m.%Y"), "b": date_to.strftime("%d.%m.%Y")
    }
    payments_ws["A1"].font = bold
    payments_ws.freeze_panes = "A3"
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
