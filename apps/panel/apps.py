from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class PanelConfig(AppConfig):
    name = "apps.panel"
    verbose_name = _("Панель управления")

    def ready(self):
        from . import signals  # noqa: F401
