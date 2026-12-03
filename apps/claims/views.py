"""
Претензии на сайте. Снабженец: открыть по своему заказу, список, карточка. Дилер: претензии по его заказам
БЕЗ данных снабженца (имя, фирма, телефон, адрес), объяснение. Фото — только участникам и команде.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from apps.accounts.permissions import dealer_required, is_team_member, supplier_required
from apps.core.security import rate_limit
from apps.orders.models import Order

from . import services
from .forms import ClaimForm, ExplanationForm
from .models import Claim, ClaimPhoto


@supplier_required
@rate_limit("upload")
def claim_create(request, order_pk):
    order = get_object_or_404(Order, pk=order_pk, supplier__user=request.user)
    reason = services.why_cannot_open(request.user, order)
    if reason:
        messages.error(request, reason)
        return redirect("orders:detail", pk=order.pk)
    form = ClaimForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            claim = services.open_claim(request.user, order, data["kind"], data["description"], data["photos"] or [])
        except services.ClaimError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, _("Претензия %(c)s открыта. Менеджер свяжется с вами.") % {"c": claim.number})
            return redirect("claims:detail", pk=claim.pk)
    return render(request, "claims/form.html", {"form": form, "order": order,
                                                "deadline": services.claim_deadline(order)})


@supplier_required
def claim_list(request):
    claims = Claim.objects.filter(order__supplier__user=request.user).select_related("order")
    return render(request, "claims/list.html", {"page": Paginator(claims, 20).get_page(request.GET.get("page"))})


@supplier_required
def claim_detail(request, pk):
    claim = get_object_or_404(Claim.objects.select_related("order"), pk=pk, order__supplier__user=request.user)
    return render(request, "claims/detail.html", {"claim": claim, "photos": claim.photos.all(), "is_dealer": False})


@dealer_required
def dealer_claim_list(request):
    claims = Claim.objects.filter(order__dealer__user=request.user).select_related("order")
    return render(request, "claims/dealer_list.html",
                  {"page": Paginator(claims, 20).get_page(request.GET.get("page"))})


@dealer_required
@rate_limit("form")
def dealer_claim_detail(request, pk):
    claim = get_object_or_404(Claim.objects.select_related("order"), pk=pk, order__dealer__user=request.user)
    form = ExplanationForm(request.POST or None, initial={"text": claim.dealer_explanation})
    if request.method == "POST" and form.is_valid():
        try:
            services.add_dealer_explanation(request.user.dealer_profile, claim, form.cleaned_data["text"])
        except services.ClaimError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Объяснение отправлено менеджеру."))
        return redirect("claims:dealer_detail", pk=claim.pk)
    return render(request, "claims/detail.html", {"claim": claim, "photos": claim.photos.all(), "is_dealer": True,
                                                  "form": form})


def _can_see_photo(user, claim) -> bool:
    if not user.is_authenticated:
        return False
    if is_team_member(user):
        return user.has_perm("panel.section_orders")
    return user.pk in (claim.order.supplier.user_id, claim.order.dealer.user_id)


def claim_photo(request, pk):
    """Фото претензии из приватного хранилища — только снабженцу, дилеру заказа и команде с разделом «Заказы»."""
    photo = get_object_or_404(ClaimPhoto.objects.select_related("claim__order__supplier", "claim__order__dealer"),
                              pk=pk)
    if not _can_see_photo(request.user, photo.claim):
        raise Http404
    response = FileResponse(photo.image.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response

