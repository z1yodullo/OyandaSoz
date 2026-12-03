"""
Раздел «Товары и справочник» (право `panel.section_catalog`: менеджер — только просмотр, модератор и
суперадмин — правка). Вкладки: справочник (категории → товары → марки), товары дилеров
(в каталоге / скоро скроются / скрыты по сроку / не опубликованы), предложения дилеров в справочник,
картинки-примеры.

Правка — право `panel.edit_catalog` (проверяется в каждой изменяющей вьюхе). Наценку категории здесь
не меняют: она в «Настройках» (суперадмин). Цену дилера показываем только с `panel.view_dealer_price`.
"""

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.accounts.permissions import can_view_dealer_price
from apps.catalog import services as catalog_services
from apps.catalog.imagegen import ImageGenerator, iter_positions, month_usage
from apps.catalog.models import CatalogImage, CatalogSuggestion, Category, Grade, ImageGenerationLog, Product
from apps.catalog.tasks import generate_position_image
from apps.core.forms import int_or_none
from apps.listings.models import Listing, hide_cutoff, stale_cutoff

from .forms import CategoryForm, GradeForm, ProductForm, SuggestionReviewForm
from .sections import panel_view

BULK_LIMIT = 20  # «сгенерировать недостающие» — не больше 20 за раз (контроль расходов)

LISTING_TABS = {
    "visible": gettext_lazy("В каталоге"),
    "soon": gettext_lazy("Скоро скроются"),
    "hidden": gettext_lazy("Скрыты по сроку"),
    "unpublished": gettext_lazy("Не опубликованы"),
}


def can_edit_catalog(user) -> bool:
    return user.is_active and user.is_staff and user.has_perm("panel.edit_catalog")


def _require_edit(user):
    if not can_edit_catalog(user):
        raise PermissionDenied(_("Справочник правят модератор и суперадмин."))


def _ctx(request, section_tab, **extra):
    return {"catalog_tab": section_tab, "can_edit": can_edit_catalog(request.user), **extra}


# --- Справочник ----------------------------------------------------------------------------------


@panel_view("catalog")
def catalog_index(request):
    categories = Category.objects.annotate(
        products_count=Count("products", distinct=True),
        listings_count=Count("products__listings", filter=Q(products__listings__is_active=True), distinct=True),
    ).order_by("order", "name")
    new_suggestions = CatalogSuggestion.objects.filter(status=CatalogSuggestion.Status.NEW).count()
    return render(request, "panel/catalog/index.html",
                  _ctx(request, "reference", categories=categories, new_suggestions=new_suggestions))


@panel_view("catalog")
def category_edit(request, pk=None):
    _require_edit(request.user)
    category = get_object_or_404(Category, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, instance=category)
    if request.method == "POST" and form.is_valid():
        category = form.save()
        messages.success(request, _("Категория «%(name)s» сохранена.") % {"name": category.name})
        return redirect("panel:catalog")
    return render(request, "panel/catalog/form.html",
                  _ctx(request, "reference", form=form, title=category.name if category else _("Новая категория"),
                       back_url="panel:catalog"))


@panel_view("catalog")
def product_list(request):
    products = Product.objects.select_related("category", "unit").annotate(
        grades_count=Count("grades", distinct=True),
        listings_count=Count("listings", filter=Q(listings__is_active=True), distinct=True),
    )
    category_id = int_or_none(request.GET.get("category"))
    if category_id:
        products = products.filter(category_id=category_id)
    query = request.GET.get("q", "").strip()[:100]
    if query:
        products = products.filter(Q(name__icontains=query) | Q(grades__name__icontains=query)).distinct()
    if request.GET.get("inactive") == "1":
        products = products.filter(is_active=False)
    page = Paginator(products.order_by("category__order", "order", "name"), 40).get_page(request.GET.get("page"))
    return render(
        request,
        "panel/catalog/products.html",
        _ctx(request, "reference", page=page, categories=Category.objects.order_by("order", "name"),
             category_id=category_id, query=query),
    )


@panel_view("catalog")
def product_edit(request, pk=None):
    product = get_object_or_404(Product.objects.select_related("category", "unit"), pk=pk) if pk else None
    can_edit = can_edit_catalog(request.user)
    if request.method == "POST" or product is None:
        _require_edit(request.user)
    initial = {}
    if product is None:
        initial = {"category": int_or_none(request.GET.get("category")), "name": request.GET.get("name", "")[:200]}
    form = ProductForm(request.POST or None, instance=product, initial=initial)
    if not can_edit:
        for field in form.fields.values():
            field.disabled = True
    if request.method == "POST" and form.is_valid():
        product = form.save()
        messages.success(request, _("Товар «%(name)s» сохранён.") % {"name": product.name})
        return redirect("panel:catalog_product", pk=product.pk)
    return render(
        request,
        "panel/catalog/product.html",
        _ctx(request, "reference", product=product, form=form,
             grades=product.grades.all() if product else [], grade_form=GradeForm()),
    )


@require_POST
@panel_view("catalog")
def grade_add(request, pk):
    _require_edit(request.user)
    product = get_object_or_404(Product, pk=pk)
    form = GradeForm(request.POST)
    if form.is_valid():
        if product.grades.filter(name__iexact=form.cleaned_data["name"]).exists():
            messages.error(request, _("Такая марка уже есть."))
        else:
            grade = form.save(commit=False)
            grade.product = product
            grade.save()
            messages.success(request, _("Марка «%(name)s» добавлена.") % {"name": grade.name})
    else:
        messages.error(request, _("Укажите название марки."))
    return redirect("panel:catalog_product", pk=product.pk)


@require_POST
@panel_view("catalog")
def grade_toggle(request, pk):
    """Скрыть/вернуть марку. Скрытая марка не предлагается дилерам, её товары не видны в каталоге."""
    _require_edit(request.user)
    grade = get_object_or_404(Grade, pk=pk)
    grade.is_active = not grade.is_active
    grade.save(update_fields=["is_active"])
    return redirect("panel:catalog_product", pk=grade.product_id)


# --- Товары дилеров ------------------------------------------------------------------------------


@panel_view("catalog")
def listing_list(request):
    tab = request.GET.get("tab", "visible")
    if tab not in LISTING_TABS:
        tab = "visible"
    listings = Listing.objects.with_client_price().select_related(
        "dealer__user", "product__unit", "product__category", "grade", "district"
    )
    if tab == "visible":
        listings = listings.visible()
    elif tab == "soon":
        listings = listings.visible().filter(confirmed_at__lte=stale_cutoff())
    elif tab == "hidden":
        listings = listings.published().filter(confirmed_at__lte=hide_cutoff())
    else:
        published = Listing.objects.published().values("pk")
        listings = listings.exclude(pk__in=published)
    query = request.GET.get("q", "").strip()[:100]
    if query:
        listings = listings.filter(
            Q(product__name__icontains=query) | Q(grade__name__icontains=query)
            | Q(dealer__company_name__icontains=query) | Q(dealer__user__email__icontains=query)
        )
    order = "confirmed_at" if tab in ("soon", "hidden") else "-confirmed_at"
    page = Paginator(listings.order_by(order), 40).get_page(request.GET.get("page"))
    counts = {
        "soon": Listing.objects.visible().filter(confirmed_at__lte=stale_cutoff()).count(),
        "hidden": Listing.objects.published().filter(confirmed_at__lte=hide_cutoff()).count(),
    }
    return render(
        request,
        "panel/catalog/listings.html",
        _ctx(request, "listings", tab=tab, tabs=LISTING_TABS, page=page, query=query, counts=counts,
             show_dealer_price=can_view_dealer_price(request.user)),
    )


# --- Предложения дилеров в справочник ------------------------------------------------------------


@panel_view("catalog")
def suggestion_list(request):
    status = request.GET.get("status", CatalogSuggestion.Status.NEW)
    if status not in CatalogSuggestion.Status.values and status != "all":
        status = CatalogSuggestion.Status.NEW
    suggestions = CatalogSuggestion.objects.select_related("author", "category", "product")
    if status != "all":
        suggestions = suggestions.filter(status=status)
    page = Paginator(suggestions.order_by("-created_at"), 30).get_page(request.GET.get("page"))
    return render(
        request,
        "panel/catalog/suggestions.html",
        _ctx(request, "suggestions", page=page, status=status, statuses=CatalogSuggestion.Status.choices,
             review_form=SuggestionReviewForm()),
    )


@require_POST
@panel_view("catalog")
def suggestion_review(request, pk):
    _require_edit(request.user)
    suggestion = get_object_or_404(CatalogSuggestion, pk=pk)
    form = SuggestionReviewForm(request.POST)
    if form.is_valid():
        catalog_services.review_suggestion(suggestion, form.cleaned_data["decision"], form.cleaned_data["comment"])
        messages.success(request, _("Решение сохранено, дилер получил уведомление."))
    return redirect(reverse("panel:catalog_suggestions") + f"?status={CatalogSuggestion.Status.NEW}")


# --- Картинки-примеры ----------------------------------------------------------------------------


@panel_view("catalog")
def image_list(request):
    generator = ImageGenerator()
    start = timezone.localdate().replace(day=1)
    month_logs = ImageGenerationLog.objects.filter(created_at__date__gte=start)
    images = CatalogImage.objects.select_related("product", "grade").order_by("-created_at")
    query = request.GET.get("q", "").strip()[:100]
    if query:
        images = images.filter(Q(product__name__icontains=query) | Q(grade__name__icontains=query))
    page = Paginator(images, 30).get_page(request.GET.get("page"))
    return render(
        request,
        "panel/catalog/images.html",
        _ctx(
            request, "images", page=page, query=query,
            configured=generator.is_configured,
            provider=generator.provider.name if generator.is_configured else "",
            paid=generator.is_configured and generator.provider.is_paid,
            month_total=month_usage(),
            month_ok=month_logs.filter(success=True).count(),
            month_failed=month_logs.filter(success=False).count(),
            limit=settings.IMAGE_MONTHLY_LIMIT,
            missing=sum(1 for _p in iter_positions(missing_only=True, real_only=generator.is_configured)),
            bulk_limit=BULK_LIMIT,
            can_images=request.user.has_perm("catalog.change_catalogimage"),
        ),
    )


def _require_images(user):
    if not (can_edit_catalog(user) and user.has_perm("catalog.change_catalogimage")):
        raise PermissionDenied


@require_POST
@panel_view("catalog")
def image_regenerate(request, pk):
    _require_images(request.user)
    image = get_object_or_404(CatalogImage, pk=pk)
    generate_position_image.delay(image.product_id, image.grade_id, True)
    messages.success(request, _("Перегенерация поставлена в очередь. Обновите страницу через минуту."))
    return redirect("panel:catalog_images")


@require_POST
@panel_view("catalog")
def image_generate_missing(request):
    _require_images(request.user)
    generator = ImageGenerator()
    positions = list(iter_positions(missing_only=True, real_only=generator.is_configured))[:BULK_LIMIT]
    for product, grade in positions:
        generate_position_image.delay(product.pk, grade.pk if grade else None)
    messages.success(request, _("Поставлено в очередь: %(n)s позиций.") % {"n": len(positions)})
    return redirect("panel:catalog_images")
