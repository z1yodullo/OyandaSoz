"""
История цен в панели (вкладка «История цен» раздела «Товары и справочник», право `section_catalog`).
Рынок по позиции справочника (min / средняя / max за период), резкие изменения (±15% за неделю), история
одного товара. Цену дилера видят только с `panel.view_dealer_price`; модератору — только наша цена и проценты.
"""

from datetime import timedelta

from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.permissions import can_view_dealer_price
from apps.catalog.models import Grade, Product
from apps.core.forms import int_or_none
from apps.listings import price_history
from apps.listings.models import Listing

from .catalog_views import _ctx
from .charts import fmt_price, line_chart
from .sections import panel_view

PERIODS = (30, 90, 180)


def _period(request):
    days = int_or_none(request.GET.get("days"))
    return days if days in PERIODS else 90


@panel_view("catalog")
def price_overview(request):
    days = _period(request)
    dealer_prices = can_view_dealer_price(request.user)
    product = Product.objects.filter(pk=int_or_none(request.GET.get("product"))).select_related("unit").first()
    grade = Grade.objects.filter(pk=int_or_none(request.GET.get("grade")), product=product).first() if product else None
    chart = None
    if product:
        today = timezone.localdate()
        attr = "new_price" if dealer_prices else "client_price"
        market = price_history.market_series(product, grade, today - timedelta(days=days - 1), today, attr)
        title = _("Цена дилеров по рынку") if dealer_prices else _("Наша цена по рынку")
        chart = line_chart(f"{title}: {product.name}{' ' + grade.name if grade else ''}", [m.day for m in market], [
            (_("Максимум"), [m.high for m in market], "stroke-slate-400 dark:stroke-slate-500", True),
            (_("Средняя"), [m.avg for m in market], "stroke-brand-600 dark:stroke-brand-300"),
            (_("Минимум"), [m.low for m in market], "stroke-brand-green-600 dark:stroke-brand-green-400", True),
        ], fmt_price)
    products = Product.objects.filter(is_active=True).select_related("category").order_by("category__order", "name")
    grades = product.grades.filter(is_active=True) if product else []
    return render(request, "panel/catalog/prices.html", _ctx(
        request, "prices", product=product, grade=grade, products=products, grades=grades, days=days,
        periods=PERIODS, chart=chart, sharp=price_history.sharp_changes(30), dealer_prices=dealer_prices,
    ))


@panel_view("catalog")
def price_listing(request, pk):
    listing = get_object_or_404(Listing.objects.select_related("product__unit", "grade", "dealer"), pk=pk)
    days = _period(request)
    dealer_prices = can_view_dealer_price(request.user)
    today = timezone.localdate()
    series = price_history.listing_series(listing, today - timedelta(days=days - 1), today)
    lines = [(_("Наша цена"), [p.value for p in series["client"]], "stroke-brand-600 dark:stroke-brand-300")]
    if dealer_prices:
        lines.append((_("Цена дилера"), [p.value for p in series["dealer"]], "stroke-slate-500 dark:stroke-slate-400",
                      True))
    chart = line_chart(listing.title, [p.day for p in series["client"]], lines, fmt_price)
    changes = listing.price_changes.select_related("changed_by").order_by("-changed_at")[:100]
    return render(request, "panel/catalog/price_listing.html", _ctx(
        request, "prices", listing=listing, chart=chart, changes=changes, days=days, periods=PERIODS,
        dealer_prices=dealer_prices,
    ))
