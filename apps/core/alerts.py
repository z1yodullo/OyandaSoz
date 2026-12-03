"""
Оповещения команды о сбоях (без внешних сервисов вроде Sentry — данные не уходят третьим лицам).

1. Ошибки — `StaffAlertHandler` (logging, уровень ERROR: 500 на сайте, `logger.exception` в нашем коде)
   и сигнал Celery `task_failure` (упала фоновая задача: письмо, картинка, проверка цен…) →
   уведомление всем активным суперадминам на сайте (колокольчик) и письмом.
   Письмо уходит СРАЗУ (не через Celery — сломан может быть как раз он) и без падения при ошибке SMTP;
   уведомление на сайте приходит даже если сломана почта.
   Одинаковые ошибки — не чаще раза в ERROR_ALERT_DEDUP_SECONDS (по ключу «где + тип ошибки»).
2. «Молчание» Celery — задача `heartbeat` раз в 5 минут ставит отметку в кэше; если её нет дольше
   HEARTBEAT_STALE_SECONDS, у суперадмина на главной панели красная плашка (`celery_problem`).

Секреты в оповещение не попадают: только путь, пользователь (email), тип и текст ошибки, строки трассировки.
"""

import logging
import threading
import time
import traceback

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)
_local = threading.local()

HEARTBEAT_KEY = "ops:celery_heartbeat"
WATCH_SINCE_KEY = "ops:celery_watch_since"


# --- Отправка оповещения ---------------------------------------------------------------------------


def send_alert(title: str, text: str, key: str) -> bool:
    """Оповещает суперадминов. Возвращает False, если такое же оповещение уже было недавно."""
    if not getattr(settings, "ERROR_ALERTS_ENABLED", True):
        return False
    if getattr(_local, "busy", False):  # ошибка внутри самого оповещения — не зацикливаемся
        return False
    _local.busy = True
    try:
        try:
            if not cache.add(f"ops:alert:{key}"[:200], 1, settings.ERROR_ALERT_DEDUP_SECONDS):
                return False
        except Exception:  # noqa: BLE001 — кэш недоступен: лучше лишнее письмо, чем пропущенная ошибка
            pass
        _notify_site(title, text)
        _send_mail(title, text)
        return True
    finally:
        _local.busy = False


def _recipients():
    from django.contrib.auth import get_user_model

    return list(get_user_model().objects.filter(is_superuser=True, is_active=True))


def _notify_site(title, text):
    try:
        from apps.notifications.models import Notification, NotificationKind

        for admin in _recipients():
            Notification.objects.create(recipient=admin, kind=NotificationKind.SYSTEM, title=title[:200], text=text[:2000])
    except Exception:  # noqa: BLE001
        pass


def _send_mail(title, text):
    from django.core.mail import send_mail

    emails = [u.email for u in _recipients() if u.email] + list(getattr(settings, "ERROR_ALERT_EMAILS", []))
    if not emails:
        return
    try:
        send_mail(
            f"[{settings.SITE_NAME}] ⚠ {title}"[:200], text, settings.DEFAULT_FROM_EMAIL, sorted(set(emails)),
            fail_silently=True,
        )
    except Exception:  # noqa: BLE001
        pass


def _short_traceback(exc_info, lines=12) -> str:
    if not exc_info or not exc_info[0]:
        return ""
    formatted = traceback.format_exception(*exc_info)
    return "".join(formatted[-lines:])


# --- Ошибки из logging ------------------------------------------------------------------------------


class StaffAlertHandler(logging.Handler):
    """Логи уровня ERROR → оповещение суперадминам. Ошибки Celery приходят через task_failure (ниже)."""

    SKIP_PREFIXES = ("celery", "apps.core.alerts", "django.security.DisallowedHost")

    def emit(self, record):
        if record.name.startswith(self.SKIP_PREFIXES):
            return
        try:
            request = getattr(record, "request", None)
            where = getattr(request, "path", "") or record.name
            user = getattr(getattr(request, "user", None), "email", "") if request is not None else ""
            exc_type = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
            message = record.getMessage()
            text = "\n".join(
                line for line in (
                    f"Где: {where}",
                    f"Пользователь: {user}" if user else "",
                    f"Ошибка: {exc_type} — {message}" if exc_type else f"Сообщение: {message}",
                    "",
                    _short_traceback(record.exc_info),
                ) if line is not None
            )
            send_alert(f"Ошибка на сайте: {exc_type or record.levelname}", text, f"log:{where}:{exc_type or message[:60]}")
        except Exception:  # noqa: BLE001 — оповещение не должно ронять обработку запроса
            pass


# --- Ошибки фоновых задач Celery -----------------------------------------------------------------


def on_task_failure(sender=None, task_id=None, exception=None, einfo=None, **kwargs):
    name = getattr(sender, "name", str(sender))
    exc_type = type(exception).__name__ if exception else "Ошибка"
    text = f"Задача: {name}\nОшибка: {exc_type} — {exception}\n\n{_short_traceback(getattr(einfo, 'exc_info', None))}"
    hint = ""
    if "send_email" in name:
        hint = "\nПисьма не уходят: проверьте DOCKER_EMAIL_URL в .env и команду send_test_email."
    send_alert(f"Сбой фоновой задачи: {name.rsplit('.', 1)[-1]}", text + hint, f"task:{name}:{exc_type}")


# --- Сигнал жизни Celery -------------------------------------------------------------------------


def record_heartbeat():
    cache.set(HEARTBEAT_KEY, time.time(), None)


def celery_problem() -> str:
    """Текст проблемы для плашки суперадмина или «» (всё в порядке / ещё рано судить)."""
    now = time.time()
    try:
        beat = cache.get(HEARTBEAT_KEY)
        if beat is None:
            cache.add(WATCH_SINCE_KEY, now, None)  # отметок ещё не было — ждём, считая от этого момента
            since = cache.get(WATCH_SINCE_KEY) or now
            if now - since < settings.HEARTBEAT_STALE_SECONDS:
                return ""
            minutes = int((now - since) // 60)
        else:
            if now - beat < settings.HEARTBEAT_STALE_SECONDS:
                return ""
            minutes = int((now - beat) // 60)
    except Exception:  # noqa: BLE001
        return "Кэш (Redis) недоступен — фоновые задачи и лимиты запросов не работают."
    return (
        f"Фоновые задачи не отвечают уже {minutes} мин.: письма, уведомления и проверка цен не выполняются. "
        "Проверьте контейнеры celery_worker и celery_beat (docker compose ps)."
    )
