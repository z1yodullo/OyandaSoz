"""
Раздел «Пользователи»: снабженцы и дилеры (сотрудники — в «Настройках», этап 6).

Просмотр — `panel.section_users` (менеджер, модератор, суперадмин) — только чтение.
Блокировка/разблокировка — `panel.block_users` (модератор, суперадмин), всегда с причиной.
Менеджер — «Предложить блокировку» (уведомление модераторам). Логика — `apps.accounts.services`.
"""

import re

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts import services
from apps.accounts.models import Role, VerificationStatus
from apps.accounts.permissions import can_block_users
from apps.audit.models import AuditAction, AuditLog
from apps.orders.models import Order

from .sections import can_open, panel_view
from .services import DigitsOnly
from .tables import ListState

User = get_user_model()

SORTS = {"joined": "date_joined", "name": "last_name", "email": "email"}
BLOCK_ACTIONS = (AuditAction.USER_BLOCKED, AuditAction.USER_UNBLOCKED, AuditAction.BLOCK_PROPOSED)


def _clients():
    return User.objects.filter(is_staff=False, is_superuser=False)


@panel_view("users")
def user_list(request):
    state = ListState(request, "users", sorts=SORTS, default_sort="-joined",
                      filters=("q", "role", "state", "verification"))
    users = _clients().select_related("supplier_profile", "dealer_profile")
    query = state.get("q")
    if query:
        q = Q(email__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query)
        q |= Q(supplier_profile__company_name__icontains=query) | Q(dealer_profile__company_name__icontains=query)
        digits = re.sub(r"\D", "", query)
        if len(digits) >= 4:
            users = users.annotate(phone_digits=DigitsOnly("phone"))
            q |= Q(phone_digits__contains=digits) | Q(dealer_profile__inn__startswith=digits)
            q |= Q(supplier_profile__company_inn__startswith=digits)
        users = users.filter(q)
    if state.get("role") in Role.values:
        users = users.filter(role=state.get("role"))
    if state.get("state") == "blocked":
        users = users.filter(is_active=False)
    elif state.get("state") == "active":
        users = users.filter(is_active=True)
    verification = state.get("verification")
    if verification in VerificationStatus.values:
        users = users.filter(
            Q(supplier_profile__verification_status=verification) | Q(dealer_profile__verification_status=verification)
        )
    page = state.paginate(state.apply_sort(users.distinct()))
    return render(
        request,
        "panel/users/list.html",
        {"state": state, "page": page, "roles": Role.choices, "verifications": VerificationStatus.choices},
    )


def _get_client(pk):
    user = get_object_or_404(User.objects.select_related("blocked_by"), pk=pk)
    if user.is_staff or user.is_superuser:
        raise Http404  # сотрудники — в настройках (этап 6)
    return user


@panel_view("users")
def user_detail(request, pk):
    client = _get_client(pk)
    staff = request.user
    profile = client.profile
    orders = Order.objects.none()
    if client.is_supplier and profile:
        orders = Order.objects.filter(supplier=profile)
    elif client.is_dealer and profile:
        orders = Order.objects.filter(dealer=profile)
    stats = {"orders": orders.count()}
    if client.is_supplier and profile:
        stats["demands"] = profile.demands.count() if hasattr(profile, "demands") else 0
    if client.is_dealer and profile:
        stats["listings"] = profile.listings.count()
        stats["listings_active"] = profile.listings.filter(is_active=True).count()
    history = AuditLog.objects.filter(
        object_type=User._meta.label_lower, object_id=str(client.pk), action__in=BLOCK_ACTIONS
    )[:20]
    return render(
        request,
        "panel/users/detail.html",
        {
            "client": client,
            "profile": profile,
            "orders": orders.select_related("manager").order_by("-created_at")[:20],
            "stats": stats,
            "can_orders": can_open(staff, "orders"),
            "can_verification": can_open(staff, "verification"),
            "verification_kind": "dealer" if client.is_dealer else "supplier",
            "can_block": can_block_users(staff),
            "history": history,
        },
    )


@require_POST
@panel_view("users")
def user_block(request, pk):
    client = _get_client(pk)
    if not can_block_users(request.user):
        raise PermissionDenied(_("Блокируют модератор или суперадмин."))
    try:
        services.block_user(client, request.user, request.POST.get("reason", ""))
        messages.warning(request, _("Пользователь заблокирован."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return redirect("panel:user_detail", pk=client.pk)


@require_POST
@panel_view("users")
def user_unblock(request, pk):
    client = _get_client(pk)
    if not can_block_users(request.user):
        raise PermissionDenied(_("Разблокируют модератор или суперадмин."))
    try:
        services.unblock_user(client, request.user)
        messages.success(request, _("Пользователь разблокирован."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return redirect("panel:user_detail", pk=client.pk)


@require_POST
@panel_view("users")
def user_propose_block(request, pk):
    client = _get_client(pk)
    try:
        services.propose_block(client, request.user, request.POST.get("reason", ""))
        messages.success(request, _("Предложение отправлено модераторам — решение за ними."))
    except services.VerificationError as exc:
        messages.error(request, str(exc))
    return redirect("panel:user_detail", pk=client.pk)

