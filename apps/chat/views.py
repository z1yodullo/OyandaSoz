"""
Страницы чата.

Клиент (снабженец/дилер): /chat/ — его единственный диалог с командой.
  ?listing=<id> или ?order=<id> — прикрепить к сообщению товар/заказ («О товаре: …»).
Команда: /panel/chats/ (панель управления; старые /team/chats/ перенаправляют туда).
Отправка формой (POST) работает и без WebSocket; с WebSocket сообщения приходят сразу.
"""

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import team_required
from apps.core.forms import int_or_none

from . import services

from apps.core.security import rate_limit

HISTORY = 200  # последних сообщений на странице


def _room(request, conversation, *, back_url, title):
    listing = services.context_listing(conversation, int_or_none(request.GET.get("listing")))
    order = services.context_order(conversation, int_or_none(request.GET.get("order")))
    history = list(
        conversation.messages.select_related("sender", "listing__product", "listing__grade", "order")
        .order_by("-created_at", "-id")[:HISTORY]
    )[::-1]
    services.mark_read(conversation, request.user)
    return render(
        request,
        "chat/room.html",
        {
            "conversation": conversation,
            "chat_messages": history,
            "context_listing": listing,
            "context_order": order,
            "back_url": back_url,
            "title": title,
        },
    )


def _post(request, conversation, redirect_to):
    try:
        services.post_message(
            conversation,
            request.user,
            request.POST.get("text", ""),
            listing_id=int_or_none(request.POST.get("listing")),
            order_id=int_or_none(request.POST.get("order")),
        )
    except services.ChatError as exc:
        flash.error(request, str(exc))
    return redirect(redirect_to)


@login_required
@rate_limit("chat")
def client_chat(request):
    if request.user.is_staff:
        return redirect("panel:chats")
    if not services.can_use_chat(request.user):
        raise PermissionDenied
    conversation = services.conversation_for(request.user)
    if request.method == "POST":
        return _post(request, conversation, "chat:client")
    return _room(request, conversation, back_url="", title=_("Чат с менеджером"))


# --- Команда: страницы переехали в панель управления (/panel/chats/) -------------------------------


@team_required
def team_list(request):
    """Старый адрес /team/chats/ → панель (фильтры сохраняются)."""
    query = request.GET.urlencode()
    return redirect(reverse("panel:chats") + (f"?{query}" if query else ""))


@team_required
def team_detail(request, pk):
    query = request.GET.urlencode()
    return redirect(reverse("panel:chat_detail", args=[pk]) + (f"?{query}" if query else ""))


@require_POST
@team_required
def team_assign(request, pk):
    return redirect("panel:chat_detail", pk=pk)
