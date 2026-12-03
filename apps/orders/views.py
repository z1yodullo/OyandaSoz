"""
Заказы на сайте.

Снабженец: оформление «Заказать через нас», мои заказы, суммы с НАШЕЙ ценой, предоплата и остаток.
Дилер: заказы на его товары — только его цена и выплаты ему (без клиента и нашей цены).
Менеджеры работают с заказами в админке.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import dealer_required, supplier_required, verified_supplier_required
from apps.claims import services as claim_services
from apps.core.forms import int_or_none
from apps.core.models import PlatformSettings
from apps.listings.models import Listing
from apps.procurement.models import Demand

from . import services
from .forms import OrderCreateForm
from .models import CLIENT_IN_KINDS, Order, PaymentKind
from apps.core.security import rate_limit

PAGE_SIZE = 20


@verified_supplier_required
@rate_limit("form")
def order_create(request):
    listing_id = int_or_none(request.GET.get("listing"))
    listing = (
        Listing.objects.for_catalog().filter(pk=listing_id).first() if listing_id else None
    )
    if listing is None:
        raise Http404
    supplier = request.user.supplier_profile
    demand_id = int_or_none(request.GET.get("demand"))
    demand = get_object_or_404(Demand, pk=demand_id, supplier=supplier) if demand_id else None

    initial = {"quantity": demand.quantity if demand else listing.min_batch}
    if supplier.company_address:
        initial["delivery_address"] = supplier.company_address
    form = OrderCreateForm(request.POST or None, initial=initial, listing=listing)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            order = services.create_order(
                request.user,
                listing,
                quantity=data["quantity"],
                delivery_address=data["delivery_address"],
                desired_date=data.get("desired_date"),
                comment=data.get("comment", ""),
                demand=demand,
            )
        except services.OrderError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Заказ оформлен. Менеджер свяжется с вами, уточнит доставку и предоплату."))
            return redirect("orders:detail", pk=order.pk)
    context = {
        "form": form,
        "listing": listing,
        "demand": demand,
        "prepayment_percent": PlatformSettings.load().default_prepayment_percent,
    }
    return render(request, "orders/create.html", context)


@supplier_required
def order_list(request):
    orders = Order.objects.with_payments().filter(supplier__user=request.user).order_by("-created_at")
    page = Paginator(orders, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "orders/list.html", {"page": page})


@supplier_required
def order_detail(request, pk):
    order = get_object_or_404(Order, pk=pk, supplier__user=request.user)
    payments = order.payments.filter(kind__in=[*CLIENT_IN_KINDS, PaymentKind.REFUND])
    from apps.ratings import services as ratings

    review = getattr(order, "review", None) if hasattr(order, "review") else None
    return render(
        request,
        "orders/detail.html",
        {
            "order": order, "payments": payments, "history": order.status_changes.all(),
            # оценка после «Завершён»: форма (14 дней, один раз) или уже поставленная оценка
            "review": review,
            "can_review": ratings.can_review(order, request.user),
            "review_deadline": ratings.review_deadline(order),
            "claims": order.claims.all(),
            "can_claim": not claim_services.why_cannot_open(request.user, order),
        },
    )


@require_POST
@supplier_required
def order_cancel(request, pk):
    order = get_object_or_404(Order, pk=pk, supplier__user=request.user)
    try:
        services.cancel_by_supplier(order, request.user)
    except services.OrderError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Заказ отменён."))
    return redirect("orders:detail", pk=order.pk)


# --- Дилер -------------------------------------------------------------------------------


@dealer_required
def dealer_order_list(request):
    orders = Order.objects.with_payments().filter(dealer__user=request.user).order_by("-created_at")
    page = Paginator(orders, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "orders/dealer_list.html", {"page": page})


@dealer_required
def dealer_order_detail(request, pk):
    order = get_object_or_404(Order, pk=pk, dealer__user=request.user)
    return render(
        request,
        "orders/dealer_detail.html",
        {
            "order": order,
            "payments": order.payments.filter(kind=PaymentKind.DEALER),
            "history": order.status_changes.all(),
            "dispute": order.disputes.filter(kind="cancel").first(),
            "claims": order.claims.all(),
        },
    )
