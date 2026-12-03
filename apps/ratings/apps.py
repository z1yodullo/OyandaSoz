from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class RatingsConfig(AppConfig):
    name = "apps.ratings"
    verbose_name = _("Рейтинги и уровни")

    def ready(self):
        from . import signals  # noqa: F401
