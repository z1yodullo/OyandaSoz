"""
Бизнес-логика чата: диалог клиента, отправка (с маскировкой), прочтение, рассылка по WebSocket.

Отправка идёт одним путём и из WebSocket-консьюмера, и из обычной формы (POST):
`post_message` → сохранение → после коммита событие в группу `chat_<id>` (Channels).
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.permissions import can_handle_chats, is_dealer, is_supplier, is_team_member, team_with_perm
from apps.core.masking import mask_contacts
from apps.listings.models import Listing
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify, notify_team

from .models import MAX_MESSAGE_LENGTH, Conversation, ConversationKind, Message

logger = logging.getLogger(__name__)


class ChatError(Exception):
    """Недопустимое действие в чате."""


def can_use_chat(user) -> bool:
    """Писать нашей команде могут снабженцы и дилеры (верификация не нужна — помогаем и с ней)."""
    return is_supplier(user) or is_dealer(user)


def can_access(user, conversation: Conversation) -> bool:
    """Диалог видят его клиент и сотрудники с разделом «Чаты» (менеджер, суперадмин). Больше никто."""
    if is_team_member(user):
        return can_handle_chats(user)
    return bool(user and user.is_authenticated and conversation.client_id == user.pk)


def conversation_for(user) -> Conversation:
    """Диалог клиента с командой (создаётся при первом обращении)."""
    if not can_use_chat(user):
        raise ChatError(_("Чат доступен снабженцам и дилерам."))
    kind = ConversationKind.SUPPLIER if user.is_supplier else ConversationKind.DEALER
    conversation, _created = Conversation.objects.get_or_create(client=user, defaults={"kind": kind})
    return conversation


# --- Контекст сообщения: о каком товаре / заказе речь ------------------------------------------------


def context_listing(conversation: Conversation, listing_id):
    """Товар, видимый в каталоге (или свой товар дилера). Чужой скрытый товар не прикрепить."""
    if not listing_id:
        return None
    listing = Listing.objects.filter(pk=listing_id).select_related("product", "grade").first()
    if listing is None:
        return None
    if Listing.objects.visible().filter(pk=listing.pk).exists() or listing.dealer.user_id == conversation.client_id:
        return listing
    return None


def context_order(conversation: Conversation, order_id):
    """Заказ этого клиента (как снабженца или как дилера)."""
    from apps.orders.models import Order

    if not order_id:
        return None
    qs = Order.objects.filter(pk=order_id)
    if conversation.kind == ConversationKind.SUPPLIER:
        return qs.filter(supplier__user_id=conversation.client_id).first()
    return qs.filter(dealer__user_id=conversation.client_id).first()


# --- Отправка ---------------------------------------------------------------------------------------


def _broadcast(group: str, event: dict):
    """Событие в группу Channels. Сбой Redis не должен ломать сохранение сообщения."""
    try:
        async_to_sync(get_channel_layer().group_send)(group, event)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось разослать событие в %s", group)


@transaction.atomic
def post_message(conversation: Conversation, sender, text: str, *, listing_id=None, order_id=None) -> Message:
    if not can_access(sender, conversation):
        raise ChatError(_("Нет доступа к этому диалогу."))
    text = (text or "").strip()
    if not text:
        raise ChatError(_("Пустое сообщение."))
    if len(text) > MAX_MESSAGE_LENGTH:
        raise ChatError(_("Слишком длинное сообщение (до %(n)s символов).") % {"n": MAX_MESSAGE_LENGTH})

    from_team = is_team_member(sender)
    conversation = Conversation.objects.select_for_update().get(pk=conversation.pk)
    # уведомляем только о ПЕРВОМ непрочитанном сообщении, а не о каждом
    recipient_had_unread = (
        conversation.unread_for_client() if from_team else conversation.unread_for_team()
    ) > 0

    message = Message.objects.create(
        conversation=conversation,
        sender=sender,
        from_team=from_team,
        text=mask_contacts(text),
        listing=context_listing(conversation, listing_id),
        order=context_order(conversation, order_id),
    )
    now = message.created_at
    conversation.last_message_at = now
    update = ["last_message_at"]
    if from_team:
        conversation.team_read_at = now  # свои сообщения прочитаны
        update.append("team_read_at")
        if conversation.assigned_to_id is None:
            conversation.assigned_to = sender  # первый ответивший — ответственный
            update.append("assigned_to")
    else:
        conversation.client_read_at = now
        update.append("client_read_at")
    conversation.save(update_fields=update)

    if not recipient_had_unread:
        _notify_recipient(conversation, message)

    group, event = conversation.group_name, {"type": "chat.message", "message_id": message.pk}
    transaction.on_commit(lambda: _broadcast(group, event))
    return message


def _notify_recipient(conversation: Conversation, message: Message):
    preview = message.text[:120]
    if message.from_team:
        notify(
            conversation.client,
            NotificationKind.CHAT,
            _("Новое сообщение от менеджера"),
            preview,
            url=reverse("chat:client"),
            email=True,
        )
        return
    title = _("Сообщение в чате: %(client)s") % {"client": conversation.client}
    url = reverse("panel:chat_detail", args=[conversation.pk])
    if conversation.assigned_to_id and conversation.assigned_to.is_active:
        notify(conversation.assigned_to, NotificationKind.CHAT, title, preview, url=url)
    else:
        for staff in team_with_perm("panel.section_chats"):
            notify(staff, NotificationKind.CHAT, title, preview, url=url)


def mark_read(conversation: Conversation, user) -> None:
    field = "team_read_at" if is_team_member(user) else "client_read_at"
    Conversation.objects.filter(pk=conversation.pk).update(**{field: timezone.now()})


def assign(conversation: Conversation, manager) -> Conversation:
    if not can_handle_chats(manager):
        raise ChatError(_("Назначить можно только сотрудника."))
    conversation.assigned_to = manager
    conversation.save(update_fields=["assigned_to"])
    return conversation


def unread_conversations_for_team():
    """Диалоги с непрочитанными сообщениями клиента (для значка у менеджеров)."""
    from django.db.models import Exists, F, OuterRef, Q

    newer = Message.objects.filter(conversation=OuterRef("pk"), from_team=False).filter(
        Q(conversation__team_read_at__isnull=True) | Q(created_at__gt=F("conversation__team_read_at"))
    )
    return Conversation.objects.filter(Exists(newer))
