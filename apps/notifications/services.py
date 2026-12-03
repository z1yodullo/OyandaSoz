"""
Единая точка отправки уведомлений.

Любой код проекта уведомляет пользователя только через `notify()`:
- создаётся запись на сайте (колокольчик);
- после коммита — событие по WebSocket в группу пользователя (значок обновляется сразу);
- при `email=True` письмо уходит в фоне через Celery.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction

from .consumers import user_group
from .emails import render_html
from .models import Notification
from .tasks import send_email_task

logger = logging.getLogger(__name__)


def _push(user_id, payload: dict):
    """Отправка в браузер. Если Redis недоступен — уведомление всё равно есть на сайте."""
    try:
        unread = Notification.objects.filter(recipient_id=user_id, is_read=False).count()
        async_to_sync(get_channel_layer().group_send)(
            user_group(user_id), {"type": "notify", **payload, "unread": unread}
        )
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось отправить уведомление по WebSocket пользователю %s", user_id)


def absolute_url(url: str) -> str:
    """Ссылка для письма: относительный путь дополняется адресом сайта (SITE_URL)."""
    if url and url.startswith("/"):
        return f"{settings.SITE_URL}{url}"
    return url


def notify(user, kind, title, text="", url="", email=False) -> Notification:
    notification = Notification.objects.create(
        recipient=user, kind=kind, title=str(title), text=str(text), url=url
    )
    payload = {"kind": str(kind), "title": str(title), "text": str(text)[:200], "url": url}
    transaction.on_commit(lambda: _push(user.pk, payload))
    if email and user.email:
        link = absolute_url(url)
        body = f"{text}\n\n{link}" if url else str(text)
        html = render_html(title, text, link)
        # письмо отправляем только после успешного коммита транзакции
        transaction.on_commit(
            lambda: send_email_task.delay(subject=str(title), body=body, to=[user.email], html=html)
        )
    return notification


def notify_team(kind, title, text="", url="", email=False):
    """Уведомить всю нашу команду (сотрудники is_staff, активные)."""
    from apps.accounts.permissions import team_members

    return [notify(u, kind, title, text, url, email) for u in team_members()]
