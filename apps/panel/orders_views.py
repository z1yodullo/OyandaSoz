"""
Раздел «Заказы» панели: список (поиск, фильтры, «Мои заказы», сортировка), карточка заказа со всем
в одном месте и действия (взять в работу, следующий шаг, условия, платежи), заказ по телефону.

Просмотр — право раздела `panel.section_orders`; действия — права модели заказа:
`orders.change_order` (статусы, условия, ответственный), `orders.add_payment`, `orders.add_order`.
Вся бизнес-логика — в `apps.orders.services`.
"""

import re

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import DecimalField, F, Q
from django.db.models.functions import Round
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import can_view_dealer_price
from apps.chat.models import Conversation
from apps.core.forms import int_or_none
from apps.orders import services
from apps.orders.forms import PhoneOrderForm
from apps.finance.services import new_key
from apps.orders.models import CancelFault, Order, OrderStatus, Payment, PaymentKind
from apps.ratings import services as ratings

from .forms import NoteForm, PaymentForm, StatusForm, TermsForm
from .sections import panel_view
from .services import DigitsOnly
from .tables import ListState

# Подписи кнопок «следующий шаг» — словами менеджера, а не названиями статусов
NEXT_STEP = {
    OrderStatus.CONFIRMED: _("Связались, условия согласованы"),
    OrderStatus.PREPAID: _("Предоплата получена"),
    OrderStatus.DELIVERING: _("Отправили в доставку"),
    OrderStatus.DELIVERED: _("Доставлено клиенту"),
    OrderStatus.COMPLETED: _("Завершить заказ"),
    OrderStatus.CANCELLED: _("Отменить заказ"),
}
NEXT_STEP_CONFIRM = {
    OrderStatus.CONFIRMED: _("Клиент подтвердил количество, цену и доставку? Ему придёт сообщение о предоплате."),
    OrderStatus.PREPAID: _("Предоплата получена полностью?"),
    OrderStatus.DELIVERING: _("Товар отправлен клиенту? Клиент получит уведомление."),
    OrderStatus.DELIVERED: _("Клиент получил товар? Ему придёт напоминание об остатке."),
    OrderStatus.COMPLETED: _("Клиент оплатил всё, дилеру выплачено? Заказ будет закрыт."),
    OrderStatus.CANCELLED: _("Отменить заказ? Клиент и дилер получат уведомление."),
}

SORTS = {
    "date": "created_at",
    "total": "client_total_value",
    "status": "status",
    "manager": "manager__last_name",
}


def _client_total_expression():
    money = DecimalField(max_digits=14, decimal_places=2)
    return Round(F("client_price") * F("quantity"), 2, output_field=money) + F("delivery_cost")


def _require(user, perm):
    if not user.has_perm(perm):
        raise PermissionDenied(_("Недостаточно прав для этого действия."))


def _search_q(query: str) -> Q:
    q = Q(title__icontains=query) | Q(supplier__user__email__icontains=query)
    q |= Q(supplier__user__first_name__icontains=query) | Q(supplier__user__last_name__icontains=query)
    q |= Q(supplier__company_name__icontains=query) | Q(dealer__company_name__icontains=query)
    number = re.fullmatch(r"\s*[№#]?\s*0*(\d{1,9})\s*", query)
    if number:
        q |= Q(pk=int(number.group(1)))
    digits = re.sub(r"\D", "", query)
    if len(digits) >= 4:
        q |= Q(client_phone_digits__contains=digits)
    return q


@panel_view("orders")
def order_list(request):
    state = ListState(
        request, "orders", sorts=SORTS, default_sort="-date",
        filters=("q", "status", "manager", "date_from", "date_to"),
    )
    orders = (
        Order.objects.with_payments()
        .annotate(client_total_value=_client_total_expression(), client_phone_digits=DigitsOnly("supplier__user__phone"))
        .select_related("supplier__user", "dealer", "manager")
    )
    if state.get("q"):
        orders = orders.filter(_search_q(state.get("q")))
    status = state.get("status")
    if status == "active":
        orders = orders.exclude(status__in=[OrderStatus.COMPLETED, OrderStatus.CANCELLED])
    elif status in OrderStatus.values:
        orders = orders.filter(status=status)
    manager = state.get("manager")
    if manager == "me":
        orders = orders.filter(manager=request.user)
    elif manager == "none":
        orders = orders.filter(manager__isnull=True)
    elif int_or_none(manager):
        orders = orders.filter(manager_id=int_or_none(manager))
    if parse_date(state.get("date_from") or ""):
        orders = orders.filter(created_at__date__gte=parse_date(state.get("date_from")))
    if parse_date(state.get("date_to") or ""):
        orders = orders.filter(created_at__date__lte=parse_date(state.get("date_to")))

    page = state.paginate(state.apply_sort(orders))
    staff = get_user_model().objects.filter(is_staff=True, is_active=True).order_by("first_name", "email")
    return render(
        request,
        "panel/orders/list.html",
        {
            "state": state,
            "page": page,
            "statuses": OrderStatus.choices,
            "staff": staff,
            "can_add": request.user.has_perm("orders.add_order"),
        },
    )


def _next_steps(order):
    """Кнопки следующего шага: (статус, подпись, вопрос подтверждения, причина блокировки или '')."""
    steps = []
    for status in order.allowed_transitions():
        blocked = ""
        if status == OrderStatus.PREPAID and order.prepayment_due > 0:
            blocked = _("Сначала запишите предоплату: не хватает %(sum)s сом.") % {"sum": order.prepayment_due}
        if status == OrderStatus.COMPLETED and order.client_due > 0:
            blocked = _("Клиент ещё должен %(sum)s сом.") % {"sum": order.client_due}
        steps.append((status, NEXT_STEP.get(status, status), NEXT_STEP_CONFIRM.get(status, ""), blocked))
    return steps


def _detail_context(request, order, **forms):
    user = request.user
    conversation = Conversation.objects.filter(client=order.supplier.user).first()
    chat_messages = []
    if conversation:
        chat_messages = list(conversation.messages.select_related("sender").order_by("-created_at")[:5])[::-1]
    can_change = user.has_perm("orders.change_order")
    return {
        "order": order,
        "show_dealer_price": can_view_dealer_price(user),
        "can_change": can_change,
        "can_pay": user.has_perm("orders.add_payment"),
        "can_take": can_change and order.status not in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
        and order.manager_id != user.pk and (order.manager_id is None or user.is_superuser),
        "next_steps": _next_steps(order) if can_change else [],
        "terms_form": forms.get("terms_form") or TermsForm(order=order),
        "note_form": forms.get("note_form") or NoteForm(initial={"manager_note": order.manager_note}),
        "payment_form": forms.get("payment_form") or PaymentForm(
            initial={"kind": _default_payment_kind(order), "idem": new_key()}),
        "payments": order.payments.select_related("created_by", "cash_entry", "reversal").order_by(
            "-paid_at", "-created_at"),
        "history": order.status_changes.select_related("changed_by"),
        "conversation": conversation,
        "chat_messages": chat_messages,
        "cancelled": order.status == OrderStatus.CANCELLED,
        "cancel_faults": CancelFault.choices,
        # оценки по завершённому заказу: снабженца (видит команда) и внутренняя оценка дилера менеджером
        "review": _related_or_none(order, "review"),
        "assessment": _related_or_none(order, "dealer_assessment"),
        "can_assess": can_change and order.status == OrderStatus.COMPLETED,
    }


def _related_or_none(obj, attr):
    try:
        return getattr(obj, attr)
    except Exception:  # noqa: BLE001 — RelatedObjectDoesNotExist
        return None


def _default_payment_kind(order):
    if order.status == OrderStatus.CANCELLED:
        return PaymentKind.REFUND
    return PaymentKind.PREPAYMENT if order.prepayment_due > 0 else PaymentKind.BALANCE


def _get_order(pk):
    return get_object_or_404(
        Order.objects.select_related("supplier__user", "dealer__user", "dealer__district", "manager", "listing",
                                     "demand", "product__category"),
        pk=pk,
    )


@panel_view("orders")
def order_detail(request, pk):
    order = _get_order(pk)
    return render(request, "panel/orders/detail.html", _detail_context(request, order))


@require_POST
@panel_view("orders")
def order_take(request, pk):
    _require(request.user, "orders.change_order")
    order = _get_order(pk)
    try:
        services.take_order(order, request.user)
        messages.success(request, _("Заказ %(n)s теперь ваш.") % {"n": order.number})
    except services.OrderError as exc:
        messages.error(request, str(exc))
    return redirect("panel:order_detail", pk=order.pk)


@require_POST
@panel_view("orders")
def order_status(request, pk):
    _require(request.user, "orders.change_order")
    order = _get_order(pk)
    form = StatusForm(request.POST)
    if form.is_valid():
        new_status = form.cleaned_data["status"]
        if new_status not in OrderStatus.values:
            messages.error(request, _("Неизвестный статус."))
            return redirect("panel:order_detail", pk=order.pk)
        fault = request.POST.get("cancel_fault", "")
        if new_status == OrderStatus.CANCELLED and fault not in CancelFault.values:
            messages.error(request, _("Укажите, по чьей вине отмена."))
            return redirect("panel:order_detail", pk=order.pk)
        try:
            services.change_status(order, new_status, request.user, form.cleaned_data["comment"], cancel_fault=fault)
            messages.success(request, _("Статус заказа: «%(s)s».") % {"s": OrderStatus(new_status).label})
        except services.OrderError as exc:
            messages.error(request, str(exc))
    return redirect("panel:order_detail", pk=order.pk)


@require_POST
@panel_view("orders")
def order_terms(request, pk):
    _require(request.user, "orders.change_order")
    order = _get_order(pk)
    form = TermsForm(request.POST, order=order)
    if form.is_valid():
        try:
            services.update_terms(order, request.user, **form.changed_values())
            messages.success(request, _("Условия заказа сохранены."))
            return redirect("panel:order_detail", pk=order.pk)
        except services.OrderError as exc:
            form.add_error(None, str(exc))
    return render(request, "panel/orders/detail.html", _detail_context(request, order, terms_form=form), status=400)


@require_POST
@panel_view("orders")
def order_note(request, pk):
    _require(request.user, "orders.change_order")
    order = _get_order(pk)
    form = NoteForm(request.POST)
    if form.is_valid():
        services.update_terms(order, request.user, manager_note=form.cleaned_data["manager_note"])
        messages.success(request, _("Заметка сохранена."))
    return redirect("panel:order_detail", pk=order.pk)


@require_POST
@panel_view("orders")
def order_payment(request, pk):
    _require(request.user, "orders.add_payment")
    order = _get_order(pk)
    form = PaymentForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.add_payment(order, data["kind"], data["amount"], request.user, data["paid_at"], data["note"],
                                 receipt_no=data["receipt_no"], idempotency_key=data["idem"] or None)
            messages.success(request, _("Платёж записан: %(sum)s сом.") % {"sum": data["amount"]})
            return redirect("panel:order_detail", pk=order.pk)
        except services.OrderError as exc:
            form.add_error(None, str(exc))
    return render(request, "panel/orders/detail.html", _detail_context(request, order, payment_form=form), status=400)


@require_POST
@panel_view("orders")
def payment_reverse(request, pk):
    """Сторно ошибочного платежа (причина обязательна — окно подтверждения с полем)."""
    _require(request.user, "orders.add_payment")
    payment = get_object_or_404(Payment, pk=pk)
    try:
        services.reverse_payment(payment, request.user, request.POST.get("reason", ""))
        messages.success(request, _("Платёж сторнирован."))
    except services.OrderError as exc:
        messages.error(request, str(exc))
    return redirect("panel:order_detail", pk=payment.order_id)


@panel_view("orders")
def order_phone(request):
    """Заказ по телефону: те же правила, что на сайте; менеджер сразу ответственный."""
    _require(request.user, "orders.add_order")
    form = PhoneOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            order = services.create_phone_order(
                request.user, data["supplier"], data["listing"], quantity=data["quantity"],
                delivery_address=data["delivery_address"], desired_date=data["desired_date"],
                comment=data["comment"],
            )
            messages.success(request, _("Заказ %(n)s оформлен.") % {"n": order.number})
            return redirect("panel:order_detail", pk=order.pk)
        except services.OrderError as exc:
            form.add_error(None, str(exc))
    return render(request, "panel/orders/phone.html", {"form": form})


@require_POST
@panel_view("orders")
def order_assess(request, pk):
    """Внутренняя оценка дилера менеджером (снабженцы не видят): вовремя / совпало / проблемный."""
    _require(request.user, "orders.change_order")
    order = _get_order(pk)
    try:
        ratings.assess_dealer(
            order, request.user,
            on_time=request.POST.get("on_time") == "yes", matched=request.POST.get("matched") == "yes",
            problematic=request.POST.get("problematic") == "yes", comment=request.POST.get("comment", ""),
        )
        messages.success(request, _("Оценка дилера сохранена."))
    except ratings.RatingError as exc:
        messages.error(request, str(exc))
    return redirect("panel:order_detail", pk=order.pk)
