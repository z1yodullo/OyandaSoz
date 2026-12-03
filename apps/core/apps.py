from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    name = "apps.core"
    verbose_name = _("Общие настройки")

    def ready(self):
        # регистрируем системные проверки (приватное хранилище и т.п.)
        from . import checks  # noqa: F401

        # упала фоновая задача → оповещение суперадминам (apps/core/alerts.py)
        from celery.signals import task_failure

        from .alerts import on_task_failure

        task_failure.connect(on_task_failure, weak=False, dispatch_uid="oyandasoz_task_failure_alert")
