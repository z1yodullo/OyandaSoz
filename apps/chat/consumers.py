"""
WebSocket чата: ws/chat/<id>/.

- Подключиться может только клиент этого диалога или сотрудник команды (сессия Django).
- Клиент → {"type": "message", "text": "...", "listing": id?, "order": id?} → services.post_message.
- {"type": "read"} — отметить прочитанным.
- Рассылка: services шлёт в группу событие с id сообщения, каждый консьюмер сам рендерит
  HTML для СВОЕГО пользователя (клиент видит «Менеджер», команда — имя клиента и сотрудника).
"""

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.template.loader import render_to_string

from . import services
from .models import Conversation, Message


class ChatConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.user = self.scope.get("user")
        if not self.user or not self.user.is_authenticated:
            await self.close(code=4401)
            return
        self.conversation = await self._get_conversation(self.scope["url_route"]["kwargs"]["conversation_id"])
        if self.conversation is None:
            await self.close(code=4403)
            return
        self.group = self.conversation.group_name
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if getattr(self, "group", None):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        kind = content.get("type")
        if kind == "read":
            await database_sync_to_async(services.mark_read)(self.conversation, self.user)
            return
        if kind != "message":
            return
        try:
            await database_sync_to_async(services.post_message)(
                self.conversation,
                self.user,
                str(content.get("text", "")),
                listing_id=_int(content.get("listing")),
                order_id=_int(content.get("order")),
            )
        except services.ChatError as exc:
            await self.send_json({"type": "error", "message": str(exc)})

    async def chat_message(self, event):
        html = await self._render(event["message_id"])
        if html:
            await self.send_json({"type": "message", "id": event["message_id"], "html": html})

    @database_sync_to_async
    def _get_conversation(self, conversation_id):
        conversation = Conversation.objects.filter(pk=conversation_id).select_related("client").first()
        if conversation and services.can_access(self.user, conversation):
            return conversation
        return None

    @database_sync_to_async
    def _render(self, message_id):
        message = (
            Message.objects.filter(pk=message_id, conversation_id=self.conversation.pk)
            .select_related("sender", "listing__product", "listing__grade", "order")
            .first()
        )
        if message is None:
            return ""
        # пока пользователь смотрит диалог, входящие сразу считаются прочитанными
        if message.sender_id != self.user.pk:
            services.mark_read(self.conversation, self.user)
        return render_to_string("chat/_message.html", {"m": message, "viewer": self.user})


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
