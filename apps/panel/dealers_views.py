"""
Раздел «Дилеры и рейтинги» (право раздела пользователей `panel.section_users`: менеджер, модератор, суперадмин).

- Таблица дилеров: уровень, trust score, рейтинг, число заказов; сортировка по каждому столбцу.
- Карточка дилера: разбор trust score, график по дням, оценки снабженцев (с автором — для команды),
  внутренние оценки менеджеров; суперадмин — заморозить/понизить уровень с причиной (журнал).
- Модерация оценок (право `panel.block_users`: модератор, суперадмин): скрыть комментарий,
  исключить оценку из рейтинга (накрутка), флаги подозрений.
"""

from types import SimpleNamespace

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import DealerProfile, VerificationStatus
from apps.ratings import services as ratings
from apps.ratings.models import LEVEL_ICONS, DealerLevel, OrderReview
from apps.ratings.scoring import compute, ensure_fresh
from apps.ratings.signals import enqueue_recalc

from . import charts
from .sections import panel_view
from .tables import ListState

SORTS = {"trust": "trust_score", "rating": "rating_avg", "orders": "completed_orders", "level": "level_rank",
         "name": "company_name"}


def can_moderate(user) -> bool:
    return user.has_perm("panel.block_users")


@panel_view("dealers")
def dealer_list(request):
    state = ListState(request, "dealers", sorts=SORTS, default_sort="-trust", filters=("q", "level", "frozen"))
    dealers = DealerProfile.objects.exclude(verification_status=VerificationStatus.NOT_SUBMITTED).select_related(
        "user"
    ).annotate(
        level_rank=Case(
            When(level=DealerLevel.EXPERT, then=Value(3)), When(level=DealerLevel.EXPERIENCED, then=Value(2)),
            default=Value(1), output_field=IntegerField(),
        )
    )
    q = state.get("q")
    if q:
        dealers = dealers.filter(Q(company_name__icontains=q) | Q(user__email__icontains=q) | Q(inn__startswith=q))
    if state.get("level") in DealerLevel.values:
        dealers = dealers.filter(level=state.get("level"))
    if state.get("frozen") == "1":
        dealers = dealers.filter(level_frozen=True)
    page = state.paginate(state.apply_sort(dealers))
    flagged = OrderReview.objects.filter(is_flagged=True).count()
    from apps.ratings.models import Dispute

    open_disputes = Dispute.objects.filter(status=Dispute.Status.OPEN).count()
    return render(request, "panel/dealers/list.html", {
        "state": state, "page": page, "levels": DealerLevel.choices, "icons": LEVEL_ICONS,
        "flagged": flagged, "open_disputes": open_disputes, "can_moderate": can_moderate(request.user),
    })


@panel_view("dealers")
def dealer_detail(request, pk):
    dealer = ensure_fresh(get_object_or_404(DealerProfile.objects.select_related("user", "frozen_by"), pk=pk))
    breakdown = compute(dealer)
    history = list(dealer.score_history.order_by("-date")[:60])[::-1]
    chart = None
    if history:
        points = [SimpleNamespace(day=h.date, value=h.trust_score) for h in history]
        chart = charts.bar_chart(_("Trust score по дням"), points, lambda p: p.value, charts.fmt_int)
    return render(request, "panel/dealers/detail.html", {
        "dealer": dealer, "breakdown": breakdown, "chart": chart, "history": history,
        "reviews": dealer.reviews.select_related("supplier__user", "order").order_by("-created_at")[:30],
        "assessments": dealer.assessments.select_related("manager", "order").order_by("-created_at")[:30],
        "levels": DealerLevel.choices, "icons": LEVEL_ICONS, "can_moderate": can_moderate(request.user),
    })


@require_POST
@panel_view("dealers")
def dealer_recalc(request, pk):
    dealer = get_object_or_404(DealerProfile, pk=pk)
    enqueue_recalc(dealer.pk)
    messages.success(request, _("Показатели пересчитываются."))
    return redirect("panel:dealer_detail", pk=pk)


@require_POST
@panel_view("dealers")
def dealer_freeze(request, pk):
    dealer = get_object_or_404(DealerProfile, pk=pk)
    try:
        if request.POST.get("action") == "unfreeze":
            ratings.unfreeze_level(dealer, request.user)
            messages.success(request, _("Уровень разморожен — дальше считается автоматически."))
        else:
            ratings.freeze_level(dealer, request.user, level=request.POST.get("level", ""),
                                 reason=request.POST.get("reason", ""))
            messages.warning(request, _("Уровень зафиксирован."))
    except ratings.RatingError as exc:
        messages.error(request, str(exc))
    return redirect("panel:dealer_detail", pk=pk)


# --- Модерация оценок -----------------------------------------------------------------------------


@panel_view("dealers")
def review_list(request):
    if not can_moderate(request.user):
        raise PermissionDenied(_("Модерация — для модератора и суперадмина."))
    reviews = OrderReview.objects.select_related("supplier__user", "dealer", "order", "hidden_by")
    show = request.GET.get("show", "")
    if request.GET.get("flagged") == "1" or show == "flagged":
        reviews, show = reviews.filter(is_flagged=True), "flagged"
    elif show == "low":
        reviews = reviews.filter(Q(quality__lte=2) | Q(service__lte=2))
    elif show == "comments":
        reviews = reviews.exclude(comment="")
    elif show == "hidden":
        reviews = reviews.filter(Q(comment_hidden=True) | Q(excluded=True))
    page = Paginator(reviews.order_by("-created_at"), 30).get_page(request.GET.get("page"))
    return render(request, "panel/dealers/reviews.html", {"page": page, "show": show})


@require_POST
@panel_view("dealers")
def review_moderate(request, pk):
    if not can_moderate(request.user):
        raise PermissionDenied
    review = get_object_or_404(OrderReview, pk=pk)
    action, reason = request.POST.get("action"), request.POST.get("reason", "")
    try:
        if action == "hide":
            ratings.hide_comment(review, request.user, reason)
        elif action == "show":
            ratings.show_comment(review, request.user)
        elif action == "exclude":
            ratings.set_excluded(review, request.user, True, reason)
        elif action == "include":
            ratings.set_excluded(review, request.user, False)
        messages.success(request, _("Готово."))
    except ratings.RatingError as exc:
        messages.error(request, str(exc))
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect("panel:dealer_reviews")


@panel_view("dealers")
def dispute_list(request):
    if not can_moderate(request.user):
        raise PermissionDenied(_("Споры решают модератор и суперадмин."))
    from apps.ratings.models import Dispute

    status = request.GET.get("status", Dispute.Status.OPEN)
    disputes = Dispute.objects.select_related("dealer__user", "order", "review", "resolved_by")
    if status in Dispute.Status.values:
        disputes = disputes.filter(status=status)
    page = Paginator(disputes.order_by("-created_at"), 30).get_page(request.GET.get("page"))
    return render(request, "panel/dealers/disputes.html",
                  {"page": page, "status": status, "statuses": Dispute.Status.choices})


@require_POST
@panel_view("dealers")
def dispute_resolve(request, pk):
    if not can_moderate(request.user):
        raise PermissionDenied
    from apps.ratings.models import Dispute

    dispute = get_object_or_404(Dispute, pk=pk)
    try:
        ratings.resolve_dispute(dispute, request.user, accept=request.POST.get("decision") == "accept",
                                comment=request.POST.get("comment", ""))
        messages.success(request, _("Решение сохранено, дилер получил уведомление."))
    except ratings.RatingError as exc:
        messages.error(request, str(exc))
    return redirect("panel:dealer_disputes")
