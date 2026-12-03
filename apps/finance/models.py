"""
Финансы: кассы сотрудников, смены, передачи наличных, категории расходов.

Касса = сотрудник (`holder`): наличные у него на руках. Каждая операция — запись `CashEntry` со ЗНАКОМ
(+ приход, − расход). Записи НЕИЗМЕНЯЕМЫЕ: правка и удаление запрещены на уровне модели и QuerySet;
ошибка исправляется сторно — записью с обратной суммой и ссылкой на исходную (`reverses`).

Платежи по заказам (`orders.Payment`) создают запись в кассе того, кто их записал (`services.record_payment`).
Защита от двойной отправки формы — `idempotency_key` (уникальный): повтор возвращает уже созданную запись.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

MONEY = {"max_digits": 12, "decimal_places": 2}


class ImmutableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionDenied("Финансовые записи нельзя изменять — только сторно.")

    def delete(self):
        raise PermissionDenied("Финансовые записи нельзя удалять — только сторно.")


class EntryKind(models.TextChoices):
    CLIENT_IN = "client_in", _("Оплата от клиента")
    REFUND = "refund", _("Возврат клиенту")
    DEALER = "dealer", _("Оплата дилеру")
    DELIVERY = "delivery", _("Доставка")
    EXPENSE = "expense", _("Прочий расход")
    INCOME = "income", _("Внесение в кассу")
    TRANSFER_OUT = "transfer_out", _("Передача: отправлено")
    TRANSFER_IN = "transfer_in", _("Передача: получено")
    TRANSFER_BACK = "transfer_back", _("Передача: вернулось отправителю")


# Операции, которые сотрудник вводит в кассе вручную (остальные создают платежи и передачи)
MANUAL_KINDS = (EntryKind.DELIVERY, EntryKind.EXPENSE, EntryKind.INCOME)
EXPENSE_KINDS = (EntryKind.DELIVERY, EntryKind.EXPENSE)


class ExpenseCategory(models.Model):
    name = models.CharField(_("название"), max_length=100, unique=True)
    is_active = models.BooleanField(_("активна"), default=True)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)

    class Meta:
        verbose_name = _("категория расходов")
        verbose_name_plural = _("категории расходов")
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class CashShift(models.Model):
    """
    Кассовая смена сотрудника. При закрытии сотрудник вводит фактическую сумму наличных; расхождение =
    факт − расчёт. Закрытую смену изменить нельзя. Одна открытая смена на сотрудника.
    """

    holder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cash_shifts",
                               verbose_name=_("сотрудник"))
    opened_at = models.DateTimeField(_("открыта"), default=timezone.now)
    opening_balance = models.DecimalField(_("остаток на начало (расчёт)"), **MONEY)
    closed_at = models.DateTimeField(_("закрыта"), null=True, blank=True)
    expected_balance = models.DecimalField(_("остаток по расчёту"), null=True, blank=True, **MONEY)
    actual_balance = models.DecimalField(_("наличных фактически"), null=True, blank=True, **MONEY)
    discrepancy = models.DecimalField(_("расхождение"), null=True, blank=True, **MONEY)
    note = models.CharField(_("комментарий"), max_length=300, blank=True)

    objects = ImmutableQuerySet.as_manager()

    class Meta:
        verbose_name = _("кассовая смена")
        verbose_name_plural = _("кассовые смены")
        ordering = ["-opened_at"]
        constraints = [
            models.UniqueConstraint(fields=["holder"], condition=Q(closed_at__isnull=True),
                                    name="cash_one_open_shift_per_holder"),
        ]

    def __str__(self):
        return f"Смена #{self.pk} ({self.holder})"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk, closed_at__isnull=False).exists():
            raise PermissionDenied("Закрытую смену изменить нельзя.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Смены не удаляются.")


class TransferStatus(models.TextChoices):
    PENDING = "pending", _("В пути")
    CONFIRMED = "confirmed", _("Получено")
    REJECTED = "rejected", _("Отклонено получателем")
    CANCELLED = "cancelled", _("Отменено отправителем")


class CashTransfer(models.Model):
    """
    Передача наличных между сотрудниками. Создание списывает сумму из кассы отправителя (деньги «в пути»),
    подтверждение получателем — приход в его кассу; отказ или отмена — возврат в кассу отправителя.
    """

    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+",
                               verbose_name=_("отправитель"))
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+",
                                 verbose_name=_("получатель"))
    amount = models.DecimalField(_("сумма"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY)
    note = models.CharField(_("комментарий"), max_length=300, blank=True)
    status = models.CharField(_("статус"), max_length=12, choices=TransferStatus.choices,
                              default=TransferStatus.PENDING, db_index=True)
    created_at = models.DateTimeField(_("создана"), auto_now_add=True)
    decided_at = models.DateTimeField(_("решение"), null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="+", verbose_name=_("кто решил"))
    reason = models.CharField(_("причина отказа"), max_length=300, blank=True)
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)

    class Meta:
        verbose_name = _("передача наличных")
        verbose_name_plural = _("передачи наличных")
        ordering = ["-created_at"]

    def __str__(self):
        return f"Передача #{self.pk}: {self.amount}"

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Передачи не удаляются.")


class CashEntry(models.Model):
    """Запись кассы (неизменяемая). `amount` со знаком: + приход, − расход."""

    holder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cash_entries",
                               verbose_name=_("касса (сотрудник)"))
    kind = models.CharField(_("основание"), max_length=16, choices=EntryKind.choices, db_index=True)
    amount = models.DecimalField(_("сумма (+ приход, − расход)"), **MONEY)
    entry_date = models.DateField(_("дата"), default=timezone.localdate, db_index=True)
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, null=True, blank=True,
                              related_name="cash_entries", verbose_name=_("заказ"))
    payment = models.OneToOneField("orders.Payment", on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="cash_entry", verbose_name=_("платёж"))
    transfer = models.ForeignKey(CashTransfer, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="entries", verbose_name=_("передача"))
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="entries", verbose_name=_("категория расхода"))
    shift = models.ForeignKey(CashShift, on_delete=models.PROTECT, null=True, blank=True,
                              related_name="entries", verbose_name=_("смена"))
    receipt_no = models.CharField(_("№ расписки"), max_length=50, blank=True)
    note = models.CharField(_("примечание"), max_length=300, blank=True)
    reverses = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="reversal", verbose_name=_("сторно записи"))
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+",
                                   verbose_name=_("кто записал"))
    created_at = models.DateTimeField(_("записано"), auto_now_add=True)
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)

    objects = ImmutableQuerySet.as_manager()

    class Meta:
        verbose_name = _("запись кассы")
        verbose_name_plural = _("записи кассы")
        ordering = ["-entry_date", "-created_at"]
        constraints = [models.CheckConstraint(condition=~Q(amount=0), name="cash_entry_amount_not_zero")]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.amount}"

    @property
    def is_reversal(self) -> bool:
        return self.reverses_id is not None

    @property
    def is_income(self) -> bool:
        return self.amount > 0

    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionDenied("Запись кассы нельзя изменить — оформите сторно.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Запись кассы нельзя удалить — оформите сторно.")


class FinanceSettings(models.Model):
    """Сроки оплаты для дебиторки (синглтон, правит суперадмин)."""

    prepayment_days = models.PositiveSmallIntegerField(
        _("предоплата: дней после согласования"), default=3, validators=[MaxValueValidator(90)])
    balance_days = models.PositiveSmallIntegerField(
        _("остаток: дней после доставки"), default=3, validators=[MaxValueValidator(180)])

    class Meta:
        verbose_name = _("настройки финансов")
        verbose_name_plural = _("настройки финансов")

    def __str__(self):
        return str(self._meta.verbose_name)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "FinanceSettings":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj
