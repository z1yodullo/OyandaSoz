from django.contrib import messages
from django.contrib.postgres.search import SearchRank
from django.core.paginator import Paginator
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import (
    can_browse_catalog,
    catalog_access_required,
    can_place_order,
    can_view_dealer_price,
    dealer_required,
    is_team_member,
)

from apps.panel.charts import fmt_price, line_chart

from . import price_history, ranking, services
from .forms import CatalogFilterForm, ListingForm
from .models import Listing, ListingPhoto
from .search import build_search_query
from apps.core.security import rate_limit

PAGE_SIZE = 24


# --- Каталог (публичный) ------------------------------------------------------------


def filter_catalog(form: CatalogFilterForm):
    """Применяет фильтры, поиск и сортировку к видимым карточкам."""
    qs = Listing.objects.for_catalog()
    if not form.is_valid():
        return qs.order_by("-confirmed_at")
    data = form.cleaned_data

    if data.get("category"):
        qs = qs.filter(product__category=data["category"])
    if data.get("product"):
        qs = qs.filter(product=data["product"])
    if data.get("grade"):
        qs = qs.filter(grade=data["grade"])
    # фильтр цены — по НАШЕЙ цене, которую видит покупатель
    if data.get("price_min") is not None:
        qs = qs.filter(client_price_value__gte=data["price_min"])
    if data.get("price_max") is not None:
        qs = qs.filter(client_price_value__lte=data["price_max"])
    if data.get("district"):
        qs = qs.filter(district=data["district"])
    if data.get("verified"):
        qs = qs.filter(dealer__is_trusted=True)

    query = build_search_query(data.get("q"))
    if query is not None:
        qs = qs.filter(search_vector=query).annotate(rank=SearchRank(F("search_vector"), query))

    sort = data.get("sort")
    if sort == "price":
        return qs.order_by("client_price_value", "-dealer__trust_score", "-confirmed_at")
    if sort == "-price":
        return qs.order_by("-client_price_value", "-dealer__trust_score", "-confirmed_at")
    if sort == "fresh":
        return qs.order_by("-confirmed_at")
    if query is not None:
        return qs.order_by("-rank", "-confirmed_at")
    # «Рекомендуем» — формула подбора (цена в своей позиции, надёжность, рейтинг, уровень, наличие, свежесть)
    return ranking.ranked_listings(qs.order_by("-confirmed_at"))


@catalog_access_required
def catalog(request):
    form = CatalogFilterForm(request.GET or None)
    page = Paginator(filter_catalog(form), PAGE_SIZE).get_page(request.GET.get("page"))
    context = {"form": form, "page": page}
    # HTMX обновляет только блок результатов
    if request.htmx and request.htmx.target == "results":
        return render(request, "listings/_results.html", context)
    return render(request, "listings/catalog.html", context)


def listing_detail(request, pk):
    """
    Страница товара. Покупателям — только видимые карточки.
    Владелец-дилер и наша команда могут открыть и скрытую (предпросмотр).
    """
    listing = get_object_or_404(
        Listing.objects.with_client_price()
        .with_staleness()
        .select_related("product__category", "product__unit", "grade", "dealer__user", "district")
        .prefetch_related("photos", "product__catalog_images"),
        pk=pk,
    )
    user = request.user
    is_visible = Listing.objects.visible().filter(pk=pk).exists()
    is_owner = user.is_authenticated and listing.dealer.user_id == user.pk
    # дилер открывает только свои карточки (чужие товары и цены ему не показываем — 404)
    if not can_browse_catalog(user) and not is_owner:
        raise Http404
    if not is_visible and not (is_owner or is_team_member(user)):
        raise Http404
    show_client_price = can_browse_catalog(user)
    price_chart = None
    if show_client_price:
        # график НАШЕЙ цены за 90 дней — цены дилера в данные графика не попадают
        points = price_history.client_series(listing, 90)
        price_chart = line_chart(_("Наша цена за 90 дней"), [p.day for p in points],
                                 [(_("Наша цена"), [p.value for p in points], "stroke-brand-600 dark:stroke-brand-300")],
                                 fmt_price)
    return render(
        request,
        "listings/detail.html",
        {
            "listing": listing,
            "is_visible": is_visible,
            "show_dealer_price": can_view_dealer_price(user, listing),
            # нашу цену с наценкой дилер не видит даже у своего товара
            "show_client_price": show_client_price,
            "can_order": can_place_order(user),
            "price_chart": price_chart,
        },
    )


# --- Кабинет дилера ------------------------------------------------------------------


def _own_listing(request, pk):
    # чужая карточка — 404, не раскрываем её существование
    return get_object_or_404(Listing, pk=pk, dealer=request.user.dealer_profile)


@dealer_required
def dealer_list(request):
    dealer = request.user.dealer_profile
    listings = (
        dealer.listings.all()  # без нашей цены: дилер её не видит
        .select_related("product__category", "product__unit", "grade", "dealer")
        .prefetch_related("photos", "product__catalog_images")
        .order_by("confirmed_at")  # сначала те, что пора подтвердить
    )
    return render(request, "listings/dealer/list.html", {"dealer": dealer, "listings": listings})


@dealer_required
@rate_limit("upload")
def dealer_create(request):
    return _listing_form(request, Listing())


@dealer_required
@rate_limit("upload")
def dealer_edit(request, pk):
    return _listing_form(request, _own_listing(request, pk))


def _listing_form(request, listing):
    dealer = request.user.dealer_profile
    form = ListingForm(request.POST or None, request.FILES or None, instance=listing, dealer=dealer)
    if request.method == "POST" and form.is_valid():
        is_new = listing.pk is None
        services.save_listing(form, dealer, form.cleaned_data.get("photos") or [])
        messages.success(request, _("Товар добавлен.") if is_new else _("Изменения сохранены, цена подтверждена."))
        return redirect("listings:dealer_list")
    return render(request, "listings/dealer/form.html", {"form": form, "listing": listing, "dealer": dealer})


@dealer_required
def dealer_delete(request, pk):
    listing = _own_listing(request, pk)
    if request.method == "POST":
        listing.delete()
        messages.success(request, _("Товар удалён."))
        return redirect("listings:dealer_list")
    return render(request, "listings/dealer/confirm_delete.html", {"listing": listing})


@dealer_required
@require_POST
def dealer_confirm(request, pk):
    """«Всё актуально» для одной карточки. Через HTMX возвращает обновлённую строку."""
    listing = _own_listing(request, pk)
    services.confirm_listings(request.user.dealer_profile, [listing.pk])
    if request.htmx:
        listing = Listing.objects.select_related(
            "product__unit", "grade", "dealer"
        ).prefetch_related("photos").get(pk=listing.pk)
        return render(request, "listings/dealer/_row.html", {"listing": listing})
    messages.success(request, _("Цена подтверждена."))
    return redirect("listings:dealer_list")


@dealer_required
@require_POST
def dealer_confirm_all(request):
    count = services.confirm_listings(request.user.dealer_profile)
    messages.success(request, _("Подтверждено товаров: %(n)s.") % {"n": count})
    return redirect("listings:dealer_list")


@dealer_required
@require_POST
def dealer_photo_delete(request, pk):
    photo = get_object_or_404(ListingPhoto, pk=pk, listing__dealer=request.user.dealer_profile)
    listing_id = photo.listing_id
    photo.delete()
    messages.success(request, _("Фото удалено."))
    return redirect("listings:dealer_edit", pk=listing_id)
