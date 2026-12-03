from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import cache_control
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET

from apps.accounts.permissions import dealer_required
from apps.core.forms import int_or_none

from . import services
from .forms import CatalogSuggestionForm
from .models import Grade, Product
from apps.core.security import rate_limit


def _empty_label(request):
    # в фильтрах каталога пустой вариант — «Все», в формах — «выберите»
    return _("Все") if request.GET.get("mode") == "filter" else _("— выберите —")


@require_GET
def htmx_products(request):
    """<option> товаров выбранной категории (зависимый выпадающий список, HTMX)."""
    category_id = int_or_none(request.GET.get("category"))
    products = (
        Product.objects.filter(category_id=category_id, is_active=True) if category_id else Product.objects.none()
    )
    return render(
        request,
        "catalog/_product_options.html",
        {"products": products, "empty_label": _empty_label(request)},
    )


@require_GET
def htmx_grades(request):
    """<option> марок выбранного товара + единица измерения товара."""
    product_id = int_or_none(request.GET.get("product"))
    product = Product.objects.filter(pk=product_id).select_related("unit").first() if product_id else None
    grades = Grade.objects.filter(product=product, is_active=True) if product else Grade.objects.none()
    return render(
        request,
        "catalog/_grade_options.html",
        {"grades": grades, "product": product, "empty_label": _empty_label(request)},
    )


@require_GET
@cache_control(public=True, max_age=86400)
def placeholder(request, product_id):
    """SVG-заглушка позиции, если картинки ещё нет: иконка категории и название."""
    from .images import placeholder_svg

    product = get_object_or_404(Product.objects.select_related("category"), pk=product_id)
    grade_id = int_or_none(request.GET.get("grade"))
    grade = Grade.objects.filter(pk=grade_id, product=product).first() if grade_id else None
    response = HttpResponse(placeholder_svg(product, grade), content_type="image/svg+xml; charset=utf-8")
    response["X-Content-Type-Options"] = "nosniff"
    return response


@dealer_required
@rate_limit("form")
def suggestions(request):
    """Список предложений дилера и форма нового предложения."""
    form = CatalogSuggestionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        suggestion = form.save(commit=False)
        suggestion.author = request.user
        services.submit_suggestion(suggestion)
        messages.success(request, _("Спасибо! Мы рассмотрим предложение и добавим позицию в справочник."))
        return redirect("catalog:suggestions")
    items = request.user.catalog_suggestions.select_related("category", "product")
    return render(request, "catalog/suggestions.html", {"form": form, "items": items})
