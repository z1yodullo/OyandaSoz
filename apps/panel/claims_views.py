"""
Претензии в панели (пункт меню «Претензии», право раздела заказов). Список с вкладками, карточка:
снабженец и дилер с контактами, заказ (цена дилера — по `view_dealer_price`), описание, фото, объяснение
дилера, «Взять в работу», решение. Действия — право `orders.change_order`; логика — `apps.claims.services`.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.accounts.permissions import can_view_dealer_price
from apps.claims import services
from apps.claims.forms import ResolveForm
from apps.claims.models import ACTIVE_STATUSES, Claim, ClaimStatus

from .sections import panel_view

TABS = {
    "active": gettext_lazy("Открытые"),
    "mine": gettext_lazy("Мои"),
    "closed": gettext_lazy("Закрытые"),
    "all": gettext_lazy("Все"),
}


def _require_change(user):
    if not user.has_perm("orders.change_order"):
        raise PermissionDenied(_("Нет права работать с заказами."))


@panel_view("claims")
def claim_list(request):
    tab = request.GET.get("tab") if request.GET.get("tab") in TABS else "active"
    claims = Claim.objects.select_related("order__supplier__user", "order__dealer", "manager")
    if tab == "active":
        claims = claims.filter(status__in=ACTIVE_STATUSES).order_by("created_at")
    elif tab == "mine":
        claims = claims.filter(manager=request.user, status__in=ACTIVE_STATUSES)
    elif tab == "closed":
        claims = claims.filter(status__in=[ClaimStatus.RESOLVED, ClaimStatus.REJECTED])
    page = Paginator(claims, 30).get_page(request.GET.get("page"))
    return render(request, "panel/claims/list.html", {"page": page, "tab": tab, "tabs": TABS})


def _get(pk):
    return get_object_or_404(
        Claim.objects.select_related("order__supplier__user", "order__dealer__user", "manager", "resolved_by"), pk=pk)


@panel_view("claims")
def claim_detail(request, pk, form=None):
    claim = _get(pk)
    return render(request, "panel/claims/detail.html", {
        "claim": claim, "order": claim.order, "photos": claim.photos.all(),
        "form": form or ResolveForm(), "can_change": request.user.has_perm("orders.change_order"),
        "show_dealer_price": can_view_dealer_price(request.user),
    })


@require_POST
@panel_view("claims")
def claim_take(request, pk):
    _require_change(request.user)
    try:
        services.take_claim(_get(pk), request.user)
        messages.success(request, _("Претензия у вас в работе."))
    except services.ClaimError as exc:
        messages.error(request, str(exc))
    return redirect("panel:claim_detail", pk=pk)


@require_POST
@panel_view("claims")
def claim_resolve(request, pk):
    _require_change(request.user)
    claim = _get(pk)
    form = ResolveForm(request.POST)
    if form.is_valid():
        d = form.cleaned_data
        try:
            services.resolve(claim, request.user, decision=d["decision"], culprit=d["culprit"], comment=d["comment"],
                             amount=d["amount"])
            messages.success(request, _("Решение сохранено, покупатель и дилер уведомлены."))
            return redirect("panel:claim_detail", pk=pk)
        except services.ClaimError as exc:
            form.add_error(None, str(exc))
    return claim_detail.__wrapped__(request, pk, form=form)
