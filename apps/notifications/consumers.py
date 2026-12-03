"""
WebSocket уведомлений: ws/notifications/.

Каждый вошедший пользователь подписан на свою группу `user_<id>`. `notify()` после коммита
шлёт туда событие — браузер обновляет значок колокольчика и показывает всплывашку без перезагрузки.
"""

from channels.generic.websocket import AsyncJsonWebsocketConsumer


TEAM_COUNTERS_GROUP = "team_counters"


def user_group(user_id) -> str:
    return f"user_{user_id}"


class NotificationConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        self.group = user_group(user.pk)
        await self.channel_layer.group_add(self.group, self.channel_name)
        # сотрудники ещё и слушают «изменились счётчики панели» (без данных — числа браузер берёт сам)
        self.team = TEAM_COUNTERS_GROUP if user.is_staff else None
        if self.team:
            await self.channel_layer.group_add(self.team, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if getattr(self, "group", None):
            await self.channel_layer.group_discard(self.group, self.channel_name)
        if getattr(self, "team", None):
            await self.channel_layer.group_discard(self.team, self.channel_name)

    async def panel_counters(self, event):
        await self.send_json({"type": "counters"})

    async def notify(self, event):
        await self.send_json(
            {
                "type": "notification",
                "kind": event.get("kind", ""),
                "title": event["title"],
                "text": event.get("text", ""),
                "url": event.get("url", ""),
                "unread": event.get("unread", 0),
            }
        )
