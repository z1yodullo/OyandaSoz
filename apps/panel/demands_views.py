"""
Раздел «Заявки и отклики» (право раздела заказов `panel.section_orders`).

Менеджер видит заявку снабженца (с контактами и бюджетом) и все отклики дилеров:
дилер с контактами, товар, цена дилера (по праву `panel.view_dealer_price`), наша цена, сумма, статус.
"""

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext_lazy as _

from apps.accounts.permissions import can_view_dealer_price
from apps.listings.models import Listing
from apps.listings.ranking import rank
from apps.orders.models import Order
from apps.procurement import services as procurement
from apps.procurement.models import Demand, DemandStatus, OfferStatus

from .sections import panel_view

TABS = {
    "open": _("Открытые"),
    "offers": _("С откликами"),
    "ordered": _("Оформлен заказ"),
    "closed": _("Закрытые"),
    "all": _("Все"),
}


@panel_view("demands")
def demand_list(request):
    tab = request.GET.get("tab", "open")
    if tab not in TABS:
        tab = "open"
    query = request.GET.get("q", "").strip()[:100]
    demands = Demand.objects.select_related("product__unit", "grade", "district", "supplier__user").annotate(
        active_offers=Count("offers", filter=Q(offers__status=OfferStatus.ACTIVE)),
        all_offers=Count("offers"),
    )
    if tab == "open":
        demands = demands.filter(status=DemandStatus.OPEN)
    elif tab == "offers":
        demands = demands.filter(status=DemandStatus.OPEN, active_offers__gt=0)
    elif tab in (DemandStatus.ORDERED, DemandStatus.CLOSED):
        demands = demands.filter(status=tab)
    if query:
        q = Q(product__name__icontains=query) | Q(supplier__user__email__icontains=query)
        q |= Q(supplier__user__first_name__icontains=query) | Q(supplier__user__last_name__icontains=query)
        if query.lstrip("#").isdigit():
            q |= Q(pk=int(query.lstrip("#")))
        demands = demands.filter(q)
    page = Paginator(demands.order_by("-created_at"), 25).get_page(request.GET.get("page"))
    return render(request, "panel/demands/list.html", {"tab": tab, "tabs": TABS, "query": query, "page": page})


@panel_view("demands")
def demand_detail(request, pk):
    demand = get_object_or_404(
        Demand.objects.select_related("product__unit", "product__category", "grade", "district", "supplier__user"),
        pk=pk,
    )
    offers = demand.offers.select_related(
        "dealer__user", "dealer__district", "listing__product__unit", "listing__product__category", "listing__grade"
    ).order_by("-dealer__is_trusted", "listing__price")
    orders = Order.objects.filter(demand=demand).select_related("manager")
    # оценка подбора для команды: почему этот дилер выше (у откликов — по видимым товарам)
    ranks = {r.listing.pk: r for r in rank(
        Listing.objects.with_client_price().select_related("dealer").filter(offers__demand=demand), demand.quantity)}
    offers = list(offers)
    for offer in offers:
        offer.rank = ranks.get(offer.listing_id)
    matches = procurement.ranked_matches(demand)[:10] if demand.is_open else []
    return render(
        request,
        "panel/demands/detail.html",
        {
            "demand": demand,
            "offers": offers,
            "orders": orders,
            "matches": matches,
            "show_dealer_price": can_view_dealer_price(request.user),
        },
    )
