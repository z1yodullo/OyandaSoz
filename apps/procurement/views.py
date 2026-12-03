"""
Заявки: кабинет снабженца (мои заявки, подбор, предложения) и раздел дилера
(открытые заявки, «Предложить свой товар»).

Дилер не видит, кто разместил заявку, и не видит бюджет; комментарий — с маскировкой контактов.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import (
    can_create_demand,
    dealer_required,
    is_verified_supplier,
    supplier_required,
    verified_supplier_required,
)
from apps.core.forms import int_or_none

from . import services
from .forms import DemandForm, DraftForm, OfferForm
from .models import Demand, DemandOffer, OfferStatus
from apps.core.security import rate_limit

PAGE_SIZE = 20


# --- Снабженец ---------------------------------------------------------------------------


@supplier_required
def demand_list(request):
    demands = (
        request.user.supplier_profile.demands.select_related("product__unit", "grade", "district")
        .order_by("-created_at")
    )
    page = Paginator(demands, PAGE_SIZE).get_page(request.GET.get("page"))
    draft_count = services.get_draft(request.user.supplier_profile).items.count()
    return render(
        request,
        "procurement/list.html",
        {"page": page, "can_create": can_create_demand(request.user), "draft_count": draft_count},
    )


@verified_supplier_required
@rate_limit("form")
def demand_create(request):
    initial = {}
    # «Создать заявку» со страницы товара: товар и марка подставляются
    for name in ("product", "grade"):
        value = int_or_none(request.GET.get(name))
        if value:
            initial[name] = value
    form = DemandForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        demand = services.create_demand(form, request.user.supplier_profile)
        messages.success(request, _("Заявка размещена. Ниже — подходящие товары; дилеры получили уведомление."))
        return redirect("procurement:detail", pk=demand.pk)
    return render(request, "procurement/form.html", {"form": form})


@supplier_required
@rate_limit("form")
def demand_draft(request):
    """
    Черновик заявки (позиции из калькуляторов). «Сохранить» — количества, «Удалить» — позицию,
    «Отправить» — каждая позиция становится отдельной заявкой (только после верификации).
    """
    supplier = request.user.supplier_profile
    draft = services.get_draft(supplier)
    items = draft.items.select_related("product__unit", "grade")
    action = request.POST.get("action", "")
    if request.method == "POST" and action.startswith("remove:"):
        draft.items.filter(pk=int_or_none(action.split(":", 1)[1])).delete()
        messages.success(request, _("Позиция удалена."))
        return redirect("procurement:draft")
    form = DraftForm(request.POST or None, items=items)
    if request.method == "POST" and form.is_valid():
        if action == "submit":
            if not is_verified_supplier(request.user):
                messages.warning(request, _("Отправить заявку можно после верификации. Черновик сохранён."))
                return redirect("accounts:verification")
            try:
                demands = services.submit_draft(
                    supplier, form.lines(), district=form.cleaned_data["district"],
                    needed_by=form.cleaned_data["needed_by"], comment=form.cleaned_data["comment"],
                )
            except services.DemandError as exc:
                messages.error(request, str(exc))
                return redirect("procurement:draft")
            messages.success(request, _("Размещено заявок: %(n)s. Дилеры получили уведомления.") % {"n": len(demands)})
            return redirect("procurement:list")
        for item, quantity, _budget in form.lines():
            if item.quantity != quantity:
                item.quantity = quantity
                item.save(update_fields=["quantity"])
        messages.success(request, _("Черновик сохранён."))
        return redirect("procurement:draft")
    return render(request, "procurement/draft.html", {
        "form": form, "can_submit": is_verified_supplier(request.user),
    })


def _own_demand(request, pk):
    return get_object_or_404(
        Demand.objects.select_related("product__unit", "grade", "district"),
        pk=pk,
        supplier__user=request.user,
    )


@supplier_required
def demand_detail(request, pk):
    demand = _own_demand(request, pk)
    # порядок — формула подбора; снабженцу передаём только карточки (без оценок и разбивки)
    offers = [r.listing for r in services.ranked_offers(demand)] if demand.is_open else []
    offered_ids = {listing.pk for listing in offers}
    # автоподбор без тех товаров, которые дилеры уже предложили (они показаны выше)
    matches = ([r.listing for r in services.ranked_matches(demand) if r.listing.pk not in offered_ids][:30]
               if demand.is_open else [])
    return render(
        request,
        "procurement/detail.html",
        {"demand": demand, "offers": offers, "matches": matches},
    )


@require_POST
@supplier_required
def demand_close(request, pk):
    demand = _own_demand(request, pk)
    try:
        services.close_demand(demand)
    except services.DemandError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Заявка закрыта."))
    return redirect("procurement:detail", pk=demand.pk)


# --- Дилер -------------------------------------------------------------------------------


@dealer_required
def dealer_demand_list(request):
    dealer = request.user.dealer_profile
    if request.GET.get("tab") == "offers":
        return _dealer_offers(request, dealer)
    only_mine = request.GET.get("all") != "1"
    demands = services.demands_for_dealer(dealer, only_mine=only_mine)
    page = Paginator(demands, PAGE_SIZE).get_page(request.GET.get("page"))
    offered = set(
        DemandOffer.objects.filter(dealer=dealer, status=OfferStatus.ACTIVE, demand__in=page.object_list)
        .values_list("demand_id", flat=True)
    )
    return render(
        request,
        "procurement/dealer_list.html",
        {"page": page, "only_mine": only_mine, "offered": offered, "dealer": dealer},
    )


def _dealer_offers(request, dealer):
    """Вкладка «Мои отклики»: все отклики дилера со статусами (Отправлен / Выбран / Не выбран / Заявка закрыта)."""
    offers = (
        DemandOffer.objects.filter(dealer=dealer)
        .select_related("demand__product__unit", "demand__grade", "listing__product", "listing__grade")
        .order_by("-updated_at")
    )
    page = Paginator(offers, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "procurement/dealer_offers.html", {"page": page, "dealer": dealer})


@dealer_required
@rate_limit("form")
def dealer_demand_detail(request, pk):
    dealer = request.user.dealer_profile
    demand = get_object_or_404(Demand.objects.select_related("product__unit", "grade", "district"), pk=pk)
    my_offer = demand.offers.filter(dealer=dealer).select_related("listing__product", "listing__grade").first()
    # закрытую заявку дилер видит, только если откликался на неё
    if not demand.is_open and my_offer is None:
        raise Http404

    initial = {"listing": my_offer.listing_id} if my_offer else None
    form = OfferForm(request.POST or None, dealer=dealer, demand=demand, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            services.make_offer(dealer, demand, form.cleaned_data["listing"])
        except services.DemandError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                _("Отклик обновлён.") if my_offer else
                _("Отклик отправлен. Снабженец увидит ваш товар с ценой платформы, менеджер свяжется с вами."),
            )
        return redirect("procurement:dealer_detail", pk=demand.pk)
    return render(
        request,
        "procurement/dealer_detail.html",
        {"demand": demand, "form": form, "my_offer": my_offer, "dealer": dealer},
    )


@require_POST
@dealer_required
def dealer_offer_withdraw(request, pk):
    offer = get_object_or_404(DemandOffer, pk=pk, dealer__user=request.user)
    try:
        services.withdraw_offer(request.user.dealer_profile, offer)
    except services.DemandError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Предложение отозвано."))
    return redirect("procurement:dealer_detail", pk=offer.demand_id)
