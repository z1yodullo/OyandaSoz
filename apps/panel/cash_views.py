"""
Раздел «Финансы» (право `panel.section_finance`): касса и смены, передачи наличных, дебиторка, кредиторка,
акты сверки, отчёты. Менеджер видит только свою кассу и свои заказы; все кассы и заказы — `panel.view_all_cash`
(суперадмин); прибыль и убытки — `panel.view_revenue`. Бизнес-логика — в `apps.finance.services`.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.core.forms import int_or_none
from apps.core.security import rate_limit
from apps.finance import acts, debts, reports
from apps.finance import services as cash
from apps.finance.forms import ActForm, CashEntryForm, ShiftCloseForm, TransferForm
from apps.finance.models import CashEntry, CashShift, CashTransfer, TransferStatus

from . import finance as finance_helpers
from .sections import panel_view


def _ctx(request, tab, **extra):
    return {"finance_tab": tab, "all_cash": cash.can_view_all_cash(request.user),
            "show_revenue": request.user.has_perm("panel.view_revenue"), **extra}


def _holder(request):
    """Чья касса открыта: своя; суперадмин может выбрать любую (?holder=<id>)."""
    holder_id = int_or_none(request.GET.get("holder"))
    if holder_id and holder_id != request.user.pk:
        if not cash.can_view_all_cash(request.user):
            raise PermissionDenied(_("Чужую кассу видит только суперадмин."))
        return get_object_or_404(get_user_model(), pk=holder_id, is_staff=True)
    return request.user


@panel_view("finance")
@rate_limit("form")
def finance_cash(request):
    holder = _holder(request)
    own = holder.pk == request.user.pk
    entry_form = CashEntryForm(request.POST if request.POST.get("action") == "entry" else None, user=request.user)
    close_form = ShiftCloseForm(request.POST if request.POST.get("action") == "close" else None)
    if request.method == "POST":
        if not own:
            raise PermissionDenied(_("Операции — только в своей кассе."))
        action = request.POST.get("action")
        try:
            if action == "open":
                cash.open_cash_shift(request.user)
                messages.success(request, _("Смена открыта."))
                return redirect("panel:finance_cash")
            if action == "close" and close_form.is_valid():
                shift = cash.close_cash_shift(request.user, close_form.cleaned_data["actual"],
                                              close_form.cleaned_data["note"])
                if shift.discrepancy:
                    messages.warning(request, _("Смена закрыта с расхождением %(d)s сом. Суперадмин уведомлён.")
                                     % {"d": shift.discrepancy})
                else:
                    messages.success(request, _("Смена закрыта, расхождений нет."))
                return redirect("panel:finance_cash")
            if action == "entry" and entry_form.is_valid():
                data = entry_form.cleaned_data
                cash.add_entry(request.user, kind=data["kind"], amount=data["amount"], category=data["category"],
                               order=data["order"], receipt_no=data["receipt_no"], note=data["note"],
                               entry_date=data["entry_date"], key=data["idem"])
                messages.success(request, _("Операция записана."))
                return redirect("panel:finance_cash")
        except cash.FinanceError as exc:
            messages.error(request, str(exc))
            if action != "entry":
                return redirect("panel:finance_cash")
            entry_form.add_error(None, str(exc))
    entries = (CashEntry.objects.filter(holder=holder)
               .select_related("order", "category", "created_by", "reverses")
               .order_by("-entry_date", "-created_at")[:100])
    reversed_ids = set(CashEntry.objects.filter(holder=holder, reverses__isnull=False)
                       .values_list("reverses_id", flat=True))
    return render(request, "panel/finance/cash.html", _ctx(
        request, "cash", holder=holder, own=own, balance=cash.balance(holder),
        in_transit=cash.in_transit_from(holder), shift=cash.open_shift(holder),
        shifts=CashShift.objects.filter(holder=holder)[:10], entries=entries, reversed_ids=reversed_ids,
        entry_form=entry_form, close_form=close_form,
        holders=cash.cash_holders() if cash.can_view_all_cash(request.user) else [],
    ))


@require_POST
@panel_view("finance")
def cash_entry_reverse(request, pk):
    entry = get_object_or_404(CashEntry, pk=pk)
    try:
        cash.reverse_entry(request.user, entry, request.POST.get("reason", ""))
        messages.success(request, _("Запись сторнирована."))
    except cash.FinanceError as exc:
        messages.error(request, str(exc))
    if entry.holder_id != request.user.pk:
        return redirect(f"{reverse('panel:finance_cash')}?holder={entry.holder_id}")
    return redirect("panel:finance_cash")


@panel_view("finance")
@rate_limit("form")
def finance_transfers(request):
    form = TransferForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            cash.create_transfer(request.user, data["receiver"], data["amount"], data["note"], key=data["idem"])
            messages.success(request, _("Передача создана — деньги «в пути», пока получатель не подтвердит."))
            return redirect("panel:finance_transfers")
        except cash.FinanceError as exc:
            form.add_error(None, str(exc))
    mine = CashTransfer.objects.select_related("sender", "receiver")
    if not cash.can_view_all_cash(request.user):
        mine = mine.filter(Q(sender=request.user) | Q(receiver=request.user))
    return render(request, "panel/finance/transfers.html", _ctx(
        request, "transfers", form=form, balance=cash.balance(request.user),
        incoming=mine.filter(receiver=request.user, status=TransferStatus.PENDING),
        transfers=mine[:100],
    ))


@require_POST
@panel_view("finance")
def transfer_decide(request, pk):
    transfer = get_object_or_404(CashTransfer, pk=pk)
    try:
        if request.POST.get("action") == "confirm":
            cash.confirm_transfer(request.user, transfer)
            messages.success(request, _("Получение подтверждено — сумма в вашей кассе."))
        else:
            cash.return_transfer(request.user, transfer, request.POST.get("reason", ""))
            messages.success(request, _("Деньги возвращены в кассу отправителя."))
    except cash.FinanceError as exc:
        messages.error(request, str(exc))
    return redirect("panel:finance_transfers")


@panel_view("finance")
def finance_receivables(request):
    rows = debts.receivables(request.user)
    return render(request, "panel/finance/receivables.html", _ctx(
        request, "receivables", groups=debts.group_receivables(rows),
        total=sum((r.due for r in rows), debts.ZERO), overdue=sum((r.overdue for r in rows), debts.ZERO),
    ))


@panel_view("finance")
def finance_payables(request):
    rows = debts.payables(request.user)
    return render(request, "panel/finance/payables.html", _ctx(
        request, "payables", groups=debts.group_payables(rows), total=sum((r.due for r in rows), debts.ZERO),
        show_dealer_price=request.user.has_perm("panel.view_dealer_price"),
    ))


@panel_view("finance")
@rate_limit("documents", method="GET")
def finance_acts(request):
    default_from, default_to = finance_helpers.default_period()
    data = request.GET if request.GET.get("party") else None
    form = ActForm(data, user=request.user, initial={"date_from": default_from, "date_to": default_to})
    act = None
    if form.is_bound and form.is_valid():
        d = form.cleaned_data
        act = acts.build_act(d["party"], d["profile"], d["date_from"], d["date_to"], request.user)
        fmt = request.GET.get("format")
        if fmt in ("pdf", "xlsx"):
            log_action(AuditAction.ACT_EXPORT, party=d["party"], counterparty=act.name, format=fmt,
                       date_from=d["date_from"], date_to=d["date_to"])
            if fmt == "pdf":
                content, ctype = acts.build_pdf(act), "application/pdf"
            else:
                content = acts.build_xlsx(act)
                ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            response = HttpResponse(content, content_type=ctype)
            response["Content-Disposition"] = (
                f'attachment; filename="akt-sverki-{d["party"]}-{d["profile"].pk}-{d["date_to"]:%Y%m%d}.{fmt}"')
            response["Cache-Control"] = "private, no-store"
            return response
    return render(request, "panel/finance/acts.html", _ctx(request, "acts", form=form, act=act,
                                                           query=request.GET.urlencode()))


@panel_view("finance")
def finance_reports(request):
    if not request.user.has_perm("panel.view_revenue"):
        raise PermissionDenied(_("Отчёты о прибыли — только суперадмину."))
    default_from, default_to = finance_helpers.default_period()
    date_from = parse_date(request.GET.get("date_from") or "") or default_from
    date_to = parse_date(request.GET.get("date_to") or "") or default_to
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return render(request, "panel/finance/reports.html", _ctx(
        request, "reports", date_from=date_from, date_to=date_to,
        pnl=reports.profit_and_loss(date_from, date_to), flow=reports.cash_flow(date_from, date_to),
    ))
