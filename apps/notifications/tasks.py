"""Фоновые задачи Celery для писем."""

import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .emails import attach_logo

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    autoretry_for=(OSError,),
    retry_backoff=30,
    retry_kwargs={"max_retries": 5},
)
def send_email_task(self, subject, body, to, html=None, from_email=None):
    """Отправляет письмо. При сетевой ошибке повторяет попытку с нарастающей паузой."""
    message = EmailMultiAlternatives(
        subject=subject,
        body=body,
        from_email=from_email or settings.DEFAULT_FROM_EMAIL,
        to=list(to),
    )
    if html:
        message.attach_alternative(html, "text/html")
        attach_logo(message)
    message.send()
    logger.info("Письмо «%s» отправлено: %s", subject, ", ".join(to))
