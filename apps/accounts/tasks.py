"""Фоновые задачи верификации."""

from celery import shared_task

from . import services


@shared_task
def run_auto_check(model_label, pk):
    """Онлайн-проверка документов через провайдер (verification.py)."""
    services.run_auto_check_by_label(model_label, pk)


@shared_task
def expire_outdated_passports():
    """Снимает верификацию с просроченными паспортами. Расписание (раз в день) — в админке."""
    return services.expire_outdated_passports()
