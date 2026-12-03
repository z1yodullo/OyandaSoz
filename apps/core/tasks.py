"""Служебные фоновые задачи."""

from celery import shared_task

from .alerts import record_heartbeat


@shared_task
def heartbeat():
    """Сигнал жизни Celery (worker + beat) раз в 5 минут — см. apps/core/alerts.py."""
    record_heartbeat()
