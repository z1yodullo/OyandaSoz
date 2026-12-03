"""
Запись в журнал действий. Весь проект пишет журнал только через `log_action()`.

Текущий запрос (для IP и браузера) берётся из `AuditRequestMiddleware`, поэтому сервисам
(`orders.services`, `accounts.services` …) не нужно передавать request.
Сбой записи журнала логируется и не ломает основное действие.
"""

import contextvars
import logging

from django.db import transaction

from apps.core.net import get_client_ip

from .models import AuditLog

logger = logging.getLogger(__name__)

_current_request = contextvars.ContextVar("audit_request", default=None)


def current_request():
    return _current_request.get()


class AuditRequestMiddleware:
    """Запоминает текущий запрос на время его обработки."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_request.set(request)
        try:
            return self.get_response(request)
        finally:
            _current_request.reset(token)


def log_action(action, *, actor=None, obj=None, request=None, ip=None, **details) -> AuditLog | None:
    request = request or current_request()
    if actor is None and request is not None:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            actor = user
    entry = AuditLog(action=action, details=_jsonable(details))
    if actor is not None and getattr(actor, "pk", None):
        entry.actor = actor
        entry.actor_email = actor.email
    if request is not None:
        entry.ip = ip or get_client_ip(request) or None
        entry.user_agent = request.META.get("HTTP_USER_AGENT", "")[:255]
    elif ip:
        entry.ip = ip
    if obj is not None:
        entry.object_type = obj._meta.label_lower
        entry.object_id = str(obj.pk)
        entry.object_repr = str(obj)[:200]
    try:
        with transaction.atomic():  # точка сохранения: сбой журнала не портит внешнюю транзакцию
            entry.save()
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось записать действие %s в журнал", action)
        return None
    return entry


def _jsonable(value):
    """Подробности — только простые типы (Decimal, даты, lazy-строки → строки)."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)
