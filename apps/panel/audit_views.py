"""
Раздел «Журнал действий» (право `panel.section_audit` — только суперадмин). Только чтение:
изменить или удалить запись нельзя ни здесь, ни в админке (см. apps/audit/models.py).
"""

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.utils.dateparse import parse_date

from apps.audit.models import AuditAction, AuditLog

from .sections import panel_view


@panel_view("audit")
def audit_list(request):
    entries = AuditLog.objects.all()
    action = request.GET.get("action", "")
    if action in AuditAction.values:
        entries = entries.filter(action=action)
    actor = request.GET.get("actor", "").strip()[:254]
    if actor:
        entries = entries.filter(actor_email__icontains=actor)
    query = request.GET.get("q", "").strip()[:200]
    if query:
        q = Q(object_repr__icontains=query) | Q(object_id=query)
        if _is_ip(query):
            q |= Q(ip=query)
        entries = entries.filter(q)
    date_from = parse_date(request.GET.get("date_from", "") or "")
    date_to = parse_date(request.GET.get("date_to", "") or "")
    if date_from:
        entries = entries.filter(created_at__date__gte=date_from)
    if date_to:
        entries = entries.filter(created_at__date__lte=date_to)
    user_id = request.GET.get("user", "")
    if user_id.isdigit():  # все записи об одном пользователе (ссылка из карточки сотрудника)
        entries = entries.filter(
            Q(actor_id=int(user_id)) | Q(object_type=get_user_model()._meta.label_lower, object_id=user_id)
        )
    page = Paginator(entries.order_by("-created_at", "-pk"), 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(
        request,
        "panel/audit/list.html",
        {
            "page": page,
            "actions": AuditAction.choices,
            "action": action,
            "actor": actor,
            "query": query,
            "date_from": date_from,
            "date_to": date_to,
            "querystring": params.urlencode(),
        },
    )


def _is_ip(value: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True
