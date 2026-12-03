"""
Раздел «Чаты» панели (право `panel.section_chats`: менеджер, суперадмин): все диалоги с клиентами,
непрочитанные сверху, фильтры; диалог — та же логика и тот же WebSocket, что и у клиента
(`apps.chat.services`, `static/js/chat.js`). Старые /team/chats/ перенаправляют сюда.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import BooleanField, Case, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.chat import services
from apps.chat.models import Conversation, ConversationKind
from apps.core.forms import int_or_none
from apps.core.security import rate_limit

from .sections import panel_view

HISTORY = 200


@panel_view("chats")
def chat_list(request):
    unread_ids = set(services.unread_conversations_for_team().values_list("pk", flat=True))
    qs = Conversation.objects.select_related("client", "assigned_to").filter(last_message_at__isnull=False)
    kind = request.GET.get("kind", "")
    if kind in ConversationKind.values:
        qs = qs.filter(kind=kind)
    if request.GET.get("mine") == "1":
        qs = qs.filter(assigned_to=request.user)
    if request.GET.get("unread") == "1":
        qs = qs.filter(pk__in=unread_ids)
    q = (request.GET.get("q") or "").strip()[:100]
    if q:
        qs = qs.filter(
            Q(client__email__icontains=q) | Q(client__first_name__icontains=q) | Q(client__last_name__icontains=q)
            | Q(client__phone__icontains=q)
        )
    # непрочитанные — сверху, дальше по времени последнего сообщения
    qs = qs.annotate(
        is_unread=Case(When(pk__in=unread_ids, then=Value(True)), default=Value(False), output_field=BooleanField())
    ).order_by("-is_unread", "-last_message_at")
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    return render(
        request,
        "panel/chats/list.html",
        {"page": page, "unread_ids": unread_ids, "kinds": ConversationKind.choices, "kind": kind, "q": q},
    )


@panel_view("chats")
@rate_limit("chat")
def chat_detail(request, pk):
    conversation = get_object_or_404(Conversation.objects.select_related("client", "assigned_to"), pk=pk)
    if request.method == "POST":
        try:
            services.post_message(
                conversation,
                request.user,
                request.POST.get("text", ""),
                listing_id=int_or_none(request.POST.get("listing")),
                order_id=int_or_none(request.POST.get("order")),
            )
        except services.ChatError as exc:
            messages.error(request, str(exc))
        return redirect("panel:chat_detail", pk=conversation.pk)

    history = list(
        conversation.messages.select_related("sender", "listing__product", "listing__grade", "order")
        .order_by("-created_at", "-id")[:HISTORY]
    )[::-1]
    services.mark_read(conversation, request.user)
    client = conversation.client
    return render(
        request,
        "panel/chats/room.html",
        {
            "conversation": conversation,
            "client": client,
            "chat_messages": history,
            "context_listing": services.context_listing(conversation, int_or_none(request.GET.get("listing"))),
            "context_order": services.context_order(conversation, int_or_none(request.GET.get("order"))),
            "recent_orders": _recent_orders(client),
        },
    )


def _recent_orders(client):
    """Последние заказы клиента рядом с диалогом (менеджеру не нужно искать их отдельно)."""
    from apps.orders.models import Order

    profile = client.profile
    if profile is None:
        return []
    field = "supplier" if client.is_supplier else "dealer"
    return list(Order.objects.filter(**{field: profile}).order_by("-created_at")[:5])


@require_POST
@panel_view("chats")
def chat_assign(request, pk):
    conversation = get_object_or_404(Conversation, pk=pk)
    try:
        services.assign(conversation, request.user)
        messages.success(request, _("Диалог закреплён за вами."))
    except services.ChatError as exc:
        messages.error(request, str(exc))
    return redirect("panel:chat_detail", pk=pk)
