"""
Страницы рейтинга на сайте:
- дилер: «Мой уровень» (уровень, trust score, прогресс, подсказки) и «Мои оценки» (без автора, скрытые
  модератором комментарии не показываются);
- снабженец: оценка заказа (форма в карточке заказа отправляется сюда).
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import dealer_required, supplier_required
from apps.core.security import rate_limit
from apps.orders.models import Order

from . import services
from .models import DealerLevel, OrderReview, RatingSettings
from .scoring import compute, ensure_fresh, next_level_hints


@dealer_required
def dealer_level(request):
    dealer = ensure_fresh(request.user.dealer_profile)  # без Celery показатели не «замирают»
    s = RatingSettings.load()
    b = compute(dealer, s)
    target, hints, progress = next_level_hints(dealer, b, s)
    return render(
        request,
        "ratings/dealer_level.html",
        {
            "dealer": dealer,
            "breakdown": b,
            "level_label": DealerLevel(dealer.level).label,
            "target_label": DealerLevel(target).label if target else "",
            "hints": hints,
            "progress": progress,
            "settings": s,
        },
    )


@dealer_required
def dealer_reviews(request):
    """Оценки качества и комментарии о дилере — БЕЗ автора (снабженца) и без оценки обслуживания команды."""
    reviews = (
        OrderReview.objects.filter(dealer=request.user.dealer_profile, excluded=False)
        .only("quality", "comment", "comment_hidden", "created_at", "order_id")
        .prefetch_related("disputes")
        .order_by("-created_at")
    )
    page = Paginator(reviews, 20).get_page(request.GET.get("page"))
    return render(request, "ratings/dealer_reviews.html", {"page": page, "dealer": request.user.dealer_profile})


@require_POST
@supplier_required
@rate_limit("form")
def review_order(request, pk):
    order = get_object_or_404(Order, pk=pk, supplier__user=request.user)
    try:
        services.submit_review(
            order, request.user,
            quality=_int(request.POST.get("quality")), service=_int(request.POST.get("service")),
            comment=request.POST.get("comment", ""),
        )
    except services.RatingError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Спасибо за оценку! Она помогает другим выбирать надёжных дилеров."))
    return redirect(reverse("orders:detail", args=[order.pk]) + "#review")


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


@require_POST
@dealer_required
@rate_limit("form")
def dispute_review(request, pk):
    review = get_object_or_404(OrderReview, pk=pk, dealer__user=request.user)
    try:
        services.open_dispute(request.user.dealer_profile, review=review, text=request.POST.get("text", ""))
        messages.success(request, _("Спор отправлен модератору. Решение придёт уведомлением."))
    except services.RatingError as exc:
        messages.error(request, str(exc))
    return redirect("ratings:dealer_reviews")


@require_POST
@dealer_required
@rate_limit("form")
def dispute_cancel(request, pk):
    order = get_object_or_404(Order, pk=pk, dealer__user=request.user)
    try:
        services.open_dispute(request.user.dealer_profile, order=order, text=request.POST.get("text", ""))
        messages.success(request, _("Спор отправлен модератору. Решение придёт уведомлением."))
    except services.RatingError as exc:
        messages.error(request, str(exc))
    return redirect("orders:dealer_detail", pk=order.pk)
