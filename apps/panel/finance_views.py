"""Раздел «Финансы»: платежи за период, сверка налички по сотрудникам, долги, выгрузка в Excel."""

from django.http import HttpResponse
from django.shortcuts import render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.core.forms import int_or_none
from apps.core.security import rate_limit
from apps.orders.models import PaymentKind
from apps.orders.reports import build_summary

from . import finance
from .sections import panel_view
from .tables import ListState

SORTS = {"date": "paid_at", "amount": "amount"}
FILTERS = ("date_from", "date_to", "kind", "staff")


def _period(state):
    default_from, default_to = finance.default_period()
    date_from = parse_date(state.get("date_from") or "") or default_from
    date_to = parse_date(state.get("date_to") or "") or default_to
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


def _payments(state, date_from, date_to, user):
    payments = finance.payments_in_period(date_from, date_to, user)
    if state.get("kind") in PaymentKind.values:
        payments = payments.filter(kind=state.get("kind"))
    staff_id = int_or_none(state.get("staff"))
    if staff_id:
        payments = payments.filter(created_by_id=staff_id)
    return payments


@panel_view("finance")
def finance_view(request):
    state = ListState(request, "finance", sorts=SORTS, default_sort="-date", filters=FILTERS)
    date_from, date_to = _period(state)
    payments = _payments(state, date_from, date_to, request.user)
    rows = finance.reconciliation(date_from, date_to, request.user)
    summary = build_summary(date_from, date_to)
    return render(
        request,
        "panel/finance/index.html",
        {
            "state": state,
            "date_from": date_from,
            "date_to": date_to,
            "page": state.paginate(state.apply_sort(payments)),
            "kinds": PaymentKind.choices,
            "cashiers": rows,
            "totals": finance.totals(rows),
            "summary": summary,
            "debtors": finance.own_debtors(request.user, summary.debtors)[:20],
            "finance_tab": "summary",
            "all_cash": request.user.has_perm("panel.view_all_cash"),
            "show_revenue": request.user.has_perm("panel.view_revenue"),
        },
    )


@require_GET
@panel_view("finance")
@rate_limit("documents", method="GET")
def finance_export(request):
    state = ListState(request, "finance", sorts=SORTS, default_sort="-date", filters=FILTERS)
    date_from, date_to = _period(state)
    payments = state.apply_sort(_payments(state, date_from, date_to, request.user))
    content = finance.build_xlsx(request.user, date_from, date_to, payments)
    log_action(
        AuditAction.EXPORT, what="finance", date_from=date_from, date_to=date_to,
        with_revenue=request.user.has_perm("panel.view_revenue"),
    )
    response = HttpResponse(
        content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = f'attachment; filename="oyandasoz-finance-{date_from:%Y%m%d}-{date_to:%Y%m%d}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response
