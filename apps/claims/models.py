"""
Претензии и возвраты по заказам.

Снабженец открывает претензию по своему заказу «Доставлен» / «Завершён» в течение 14 дней после доставки.
Статусы: Открыта → На рассмотрении (менеджер взял) → Решена / Отклонена. Решение — с комментарием:
полный возврат, частичный возврат, замена товара, отказ. Виновник: дилер / доставка / клиент / не установлен.

Деньги (`services.resolve`): возврат уменьшает сумму клиента (`Order.client_credit`) — дебиторка корректируется
сама; наличными возвращается только то, что клиент переплатил после уменьшения (платёж «Возврат клиенту» →
запись кассы). Вина дилера — удержание с дилера (`Order.dealer_credit`) пропорционально цене дилера → кредиторка
уменьшается; плюс штраф в trust score.

Фото — в приватном хранилище (зашифрованы), без EXIF; отдаются только участникам (`views.claim_photo`).
"""

import uuid
from pathlib import Path

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.core.storage import get_private_storage

MONEY = {"max_digits": 12, "decimal_places": 2}
CLAIM_DAYS = 14  # срок подачи после доставки
MAX_PHOTOS = 10


class ClaimKind(models.TextChoices):
    WRONG_GRADE = "wrong_grade", _("Не тот сорт / марка")
    SHORTAGE = "shortage", _("Недостача")
    DEFECT = "defect", _("Брак")
    DAMAGE = "damage", _("Повреждение при доставке")
    OTHER = "other", _("Другое")


class ClaimStatus(models.TextChoices):
    OPEN = "open", _("Открыта")
    REVIEW = "review", _("На рассмотрении")
    RESOLVED = "resolved", _("Решена")
    REJECTED = "rejected", _("Отклонена")


ACTIVE_STATUSES = (ClaimStatus.OPEN, ClaimStatus.REVIEW)


class Decision(models.TextChoices):
    FULL_REFUND = "full_refund", _("Полный возврат денег")
    PARTIAL_REFUND = "partial_refund", _("Частичный возврат")
    REPLACEMENT = "replacement", _("Замена товара")
    REFUSAL = "refusal", _("Отказ")


class Culprit(models.TextChoices):
    DEALER = "dealer", _("Дилер")
    DELIVERY = "delivery", _("Доставка")
    CLIENT = "client", _("Клиент")
    UNKNOWN = "unknown", _("Не установлен")


class Claim(models.Model):
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="claims", verbose_name=_("заказ"))
    kind = models.CharField(_("тип"), max_length=16, choices=ClaimKind.choices)
    description = models.TextField(_("описание (контакты замаскированы)"), max_length=2000)
    status = models.CharField(_("статус"), max_length=12, choices=ClaimStatus.choices, default=ClaimStatus.OPEN,
                              db_index=True)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="+", verbose_name=_("ответственный"))
    dealer_explanation = models.TextField(_("объяснение дилера (контакты замаскированы)"), blank=True, max_length=2000)
    dealer_explained_at = models.DateTimeField(_("объяснение дилера — когда"), null=True, blank=True)
    decision = models.CharField(_("решение"), max_length=16, choices=Decision.choices, blank=True)
    culprit = models.CharField(_("виновник"), max_length=12, choices=Culprit.choices, blank=True)
    decision_comment = models.TextField(_("комментарий к решению"), blank=True, max_length=2000)
    refund_amount = models.DecimalField(_("возврат клиенту (уменьшение суммы)"), default=0, **MONEY)
    cash_refund = models.DecimalField(_("выдано наличными"), default=0, **MONEY)
    dealer_deduction = models.DecimalField(_("удержано с дилера"), default=0, **MONEY)
    refund_payment = models.OneToOneField("orders.Payment", on_delete=models.PROTECT, null=True, blank=True,
                                          related_name="claim", verbose_name=_("платёж возврата"))
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+", verbose_name=_("кто решил"))
    resolved_at = models.DateTimeField(_("решена"), null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(_("открыта"), auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(_("изменена"), auto_now=True)

    class Meta:
        verbose_name = _("претензия")
        verbose_name_plural = _("претензии")
        ordering = ["-created_at"]
        constraints = [
            # по заказу — не больше одной незакрытой претензии
            models.UniqueConstraint(fields=["order"], condition=Q(status__in=["open", "review"]),
                                    name="claim_one_active_per_order"),
        ]

    def __str__(self):
        return f"Претензия №{self.pk} по заказу {self.order.number}"

    @property
    def number(self) -> str:
        return f"П-{self.pk:05d}" if self.pk else "—"

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


def claim_photo_upload_to(instance, filename):
    return f"claims/{instance.claim_id}/{uuid.uuid4().hex}{Path(filename).suffix.lower() or '.jpg'}"


class ClaimPhoto(models.Model):
    claim = models.ForeignKey(Claim, on_delete=models.CASCADE, related_name="photos")
    image = models.FileField(_("фото"), storage=get_private_storage, upload_to=claim_photo_upload_to, max_length=300)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("фото претензии")
        verbose_name_plural = _("фото претензий")
        ordering = ["pk"]
