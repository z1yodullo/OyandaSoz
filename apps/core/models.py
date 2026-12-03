"""Общие модели: базовые классы, районы, настройки платформы."""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


class TimeStampedModel(models.Model):
    """Абстрактная модель с датами создания и изменения."""

    created_at = models.DateTimeField(_("создано"), auto_now_add=True)
    updated_at = models.DateTimeField(_("изменено"), auto_now=True)

    class Meta:
        abstract = True


class District(models.Model):
    """Район Душанбе. Справочник заполняется fixture `districts.json`."""

    name = models.CharField(_("название"), max_length=100, unique=True)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_active = models.BooleanField(_("активен"), default=True)

    class Meta:
        verbose_name = _("район")
        verbose_name_plural = _("районы")
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class PlatformSettings(models.Model):
    """
    Настройки платформы, которые админ меняет без программиста.

    Всегда одна запись (pk=1). Получать через `PlatformSettings.load()`.
    """

    default_markup_percent = models.DecimalField(
        _("наценка по умолчанию, %"),
        max_digits=5,
        decimal_places=2,
        default=Decimal("10.00"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("500"))],
        help_text=_("Используется, если для категории не задана своя наценка."),
    )
    default_prepayment_percent = models.DecimalField(
        _("предоплата по умолчанию, %"),
        max_digits=5,
        decimal_places=2,
        default=Decimal("30.00"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )

    class Meta:
        verbose_name = _("настройки платформы")
        verbose_name_plural = _("настройки платформы")

    def __str__(self):
        return str(_("Настройки платформы"))

    def save(self, *args, **kwargs):
        # запись всегда одна
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # удалять единственную запись настроек нельзя
        return (0, {})

    @classmethod
    def load(cls) -> "PlatformSettings":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj
