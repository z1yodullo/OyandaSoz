"""Внутренние уведомления пользователей (колокольчик на сайте)."""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class NotificationKind(models.TextChoices):
    VERIFICATION = "verification", _("Верификация")
    LISTING_STALE = "listing_stale", _("Цена может быть неактуальной")
    LISTING_HIDDEN = "listing_hidden", _("Товар скрыт из каталога")
    DEMAND_MATCH = "demand_match", _("Новый подходящий товар по заявке")
    DEMAND_OFFER = "demand_offer", _("Предложение дилера по заявке")
    ORDER = "order", _("Заказ")
    CHAT = "chat", _("Сообщение в чате")
    SYSTEM = "system", _("Системное")


class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name=_("получатель"),
    )
    kind = models.CharField(_("тип"), max_length=32, choices=NotificationKind.choices)
    title = models.CharField(_("заголовок"), max_length=200)
    text = models.TextField(_("текст"), blank=True)
    url = models.CharField(_("ссылка"), max_length=500, blank=True)
    is_read = models.BooleanField(_("прочитано"), default=False, db_index=True)
    created_at = models.DateTimeField(_("создано"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = _("уведомление")
        verbose_name_plural = _("уведомления")
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["recipient", "is_read"])]

    def __str__(self):
        return f"{self.recipient}: {self.title}"
