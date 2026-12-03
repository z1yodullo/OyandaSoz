"""
Раздел «Верификация»: очередь проверки снабженцев и дилеров, документы рядом с анкетой, чек-лист,
«Подтвердить» / «Отклонить» (с причиной); для дилеров — чек-лист выезда на склад и значок.

Просмотр — `panel.section_verification`. Документы и паспортные данные — только с правом
`accounts.view_verificationdocument`. Решения — плюс право менять профиль
(`accounts.change_supplierprofile` / `change_dealerprofile`). Логика — `apps.accounts.services`.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts import services
from apps.accounts.models import DealerProfile, SupplierProfile, VerificationStatus
from apps.accounts.permissions import can_view_private_documents
from apps.accounts.verification import DEALER_CHECKLIST, SUPPLIER_CHECKLIST, WAREHOUSE_VISIT_CHECKLIST

from .sections import panel_view

KINDS = {"supplier": SupplierProfile, "dealer": DealerProfile}
TABS = {
    "pending": _("На проверке"),
    "visit": _("Ждут выезда на склад"),
    "rejected": _("Отклонённые"),
    "approved": _("Подтверждённые"),
    "all": _("Все"),
}


def _profiles(tab, kind, query):
    """Профили снабженцев и дилеров одним списком: (вид, профиль), старые заявки — первыми."""
    result = []
    for key, model in KINDS.items():
        if kind and kind != key:
            continue
        qs = model.objects.select_related("user")
        if tab == "visit":
            if model is not DealerProfile:
                continue
            qs = qs.filter(verification_status=VerificationStatus.APPROVED, is_trusted=False)
        elif tab in ("pending", "rejected", "approved"):
            qs = qs.filter(verification_status=tab)
        else:
            qs = qs.exclude(verification_status=VerificationStatus.NOT_SUBMITTED)
        if query:
            q = Q(user__email__icontains=query) | Q(user__first_name__icontains=query)
            q |= Q(user__last_name__icontains=query) | Q(company_name__icontains=query) | Q(user__phone__icontains=query)
            q |= dealer_inn_q(model, query)
            qs = qs.filter(q)
        result += [(key, p) for p in qs]
    oldest_first = tab in ("pending", "visit")
    result.sort(key=lambda kp: (kp[1].submitted_at is None, kp[1].submitted_at), reverse=not oldest_first)
    return result


def dealer_inn_q(model, query):
    field = "inn" if model is DealerProfile else "company_inn"
    return Q(**{f"{field}__startswith": query.strip()})


@panel_view("verification")
def verification_list(request):
    tab = request.GET.get("tab", "pending")
    if tab not in TABS:
        tab = "pending"
    kind = request.GET.get("kind", "")
    if kind not in KINDS:
        kind = ""
    query = request.GET.get("q", "").strip()[:100]
    rows = _profiles(tab, kind, query)
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    counts = {
        "pending": SupplierProfile.objects.filter(verification_status=VerificationStatus.PENDING).count()
        + DealerProfile.objects.filter(verification_status=VerificationStatus.PENDING).count(),
        "visit": DealerProfile.objects.filter(verification_status=VerificationStatus.APPROVED, is_trusted=False).count(),
    }
    return render(
        request,
        "panel/verification/list.html",
        {"tab": tab, "tabs": TABS, "kind": kind, "query": query, "page": page, "counts": counts},
    )


def _get_profile(kind, pk):
    model = KINDS.get(kind)
    if model is None:
        raise Http404
    return get_object_or_404(model.objects.select_related("user", "reviewed_by"), pk=pk)


def _change_perm(profile) -> str:
    return f"accounts.change_{profile._meta.model_name}"


def _can_review(user, profile) -> bool:
    """Решение по документам: видит документы и может менять профиль."""
    return can_view_private_documents(user) and user.has_perm(_change_perm(profile))


def _require_review(user, profile):
    if not _can_review(user, profile):
        raise PermissionDenied(_("Недостаточно прав для проверки документов."))


@panel_view("verification")
def verification_detail(request, kind, pk):
    profile = _get_profile(kind, pk)
    user = request.user
    can_docs = can_view_private_documents(user)
    checklist = DEALER_CHECKLIST if kind == "dealer" else SUPPLIER_CHECKLIST
    is_pending = profile.verification_status == VerificationStatus.PENDING
    context = {
        "kind": kind,
        "profile": profile,
        "client": profile.user,
        "can_docs": can_docs,
        "documents": profile.user.verification_documents.all() if can_docs else [],
        "checklist": [(name, label, getattr(profile, name)) for name, label in checklist],
        "can_review": _can_review(user, profile) and is_pending,
        "is_pending": is_pending,
        "passport_expired": kind == "supplier" and services.passport_expired(profile),
    }
    if kind == "dealer":
        can_badge = user.has_perm(_change_perm(profile))
        context.update(
            {
                "visit_checklist": [(name, label, getattr(profile, name)) for name, label in WAREHOUSE_VISIT_CHECKLIST],
                "can_badge": can_badge,
                "badge_ready": profile.is_verified and not profile.is_trusted,
            }
        )
    return render(request, "panel/verification/detail.html", context)


def _back(kind, profile):
    return redirect("panel:verification_detail", kind=kind, pk=profile.pk)


@require_POST
@panel_view("verification")
def verification_review(request, kind, pk):
    """Сохранить чек-лист и (по кнопке «Подтвердить») подтвердить — одним нажатием."""
    profile = _get_profile(kind, pk)
    _require_review(request.user, profile)
    try:
        services.save_checklist(profile, request.POST, request.user)
        if "_approve" in request.POST:
            services.approve_verification(profile, request.user)
            messages.success(request, _("Верификация подтверждена. Пользователь получил уведомление."))
        else:
            messages.success(request, _("Чек-лист сохранён."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return _back(kind, profile)


@require_POST
@panel_view("verification")
def verification_reject(request, kind, pk):
    profile = _get_profile(kind, pk)
    _require_review(request.user, profile)
    try:
        services.reject_verification(profile, request.user, request.POST.get("reason", ""))
        messages.warning(request, _("Верификация отклонена. Пользователь увидит причину."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return _back(kind, profile)


@require_POST
@panel_view("verification")
def verification_visit(request, pk):
    """Чек-лист выезда на склад; кнопка «Выдать значок» — сразу выдаёт «Проверенный дилер»."""
    dealer = _get_profile("dealer", pk)
    if not request.user.has_perm(_change_perm(dealer)):
        raise PermissionDenied
    visited_at = parse_date(request.POST.get("visited_at", "") or "")
    try:
        services.save_warehouse_visit(
            dealer, request.POST, request.user, visited_at=visited_at, notes=request.POST.get("visit_notes", "")[:5000]
        )
        if "_trust" in request.POST:
            services.grant_trusted_badge(dealer, request.user)
            messages.success(request, _("Значок «Проверенный дилер» выдан."))
        else:
            messages.success(request, _("Чек-лист выезда сохранён."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return _back("dealer", dealer)


@require_POST
@panel_view("verification")
def verification_untrust(request, pk):
    dealer = _get_profile("dealer", pk)
    if not request.user.has_perm(_change_perm(dealer)):
        raise PermissionDenied
    services.revoke_trusted_badge(dealer, request.user)
    messages.warning(request, _("Значок «Проверенный дилер» снят."))
    return _back("dealer", dealer)
