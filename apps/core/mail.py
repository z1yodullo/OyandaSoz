"""Почта «в два места»: основной сервер (например, Gmail) + копия в Mailpit.

Основной адрес — EMAIL_URL (в Docker — DOCKER_EMAIL_URL), копия — EMAIL_MIRROR_URL (в Docker по умолчанию
Mailpit). Получатель получает письмо в свой ящик, а команда видит копию на http://localhost:8025 —
даже если Gmail отказал (неверный пароль приложения, лимит, нет интернета).
"""

import hashlib
import logging

from django.conf import settings
from django.core.cache import cache
from django.core.mail import get_connection
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

# Повторная отправка того же письма (Celery retry при сбое Gmail) не плодит копии в Mailpit
MIRROR_DEDUP_SECONDS = 60 * 60


def _connection(config, fail_silently):
    """Подключение к серверу по словарю из env.email_url_config()."""
    names = {
        "EMAIL_HOST": "host", "EMAIL_PORT": "port", "EMAIL_HOST_USER": "username",
        "EMAIL_HOST_PASSWORD": "password", "EMAIL_USE_TLS": "use_tls", "EMAIL_USE_SSL": "use_ssl",
        "EMAIL_TIMEOUT": "timeout", "EMAIL_FILE_PATH": "file_path",
    }
    # Все параметры — явно: пропущенный Django возьмёт из настроек ОСНОВНОГО сервера (TLS, логин Gmail)
    options = {"username": "", "password": "", "use_tls": False, "use_ssl": False}
    options.update({names[k]: v for k, v in config.items() if k in names and v is not None})
    return get_connection(config["EMAIL_BACKEND"], fail_silently=fail_silently, **options)


def _fingerprint(message):
    raw = "\n".join([message.subject, ",".join(message.recipients()), message.body])
    return "mail-mirror:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


class MirrorEmailBackend(BaseEmailBackend):
    """Отправляет письмо через основной сервер и копию — в зеркало (Mailpit)."""

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        self._mirror(email_messages)
        primary = get_connection(settings.EMAIL_PRIMARY_BACKEND, fail_silently=self.fail_silently)
        return primary.send_messages(email_messages)

    def _mirror(self, email_messages):
        # Копия — сначала: если основной сервер упадёт, письмо (и код подтверждения) уже видно в Mailpit.
        fresh = [m for m in email_messages if cache.add(_fingerprint(m), 1, MIRROR_DEDUP_SECONDS)]
        if not fresh:
            return
        try:
            _connection(settings.EMAIL_MIRROR_CONFIG, fail_silently=False).send_messages(fresh)
        except Exception:  # noqa: BLE001 — сбой копии не мешает основной отправке
            cache.delete_many([_fingerprint(m) for m in fresh])  # при повторе попробуем снова
            logger.warning("Копия письма в Mailpit не отправлена", exc_info=True)
