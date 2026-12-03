"""
Журнал действий: кто, что, над чем, когда и с какого IP.

Записи только добавляются. Изменить или удалить запись нельзя ни из кода (save/delete бросают
ошибку), ни из админки (там она только для чтения). Пользователь может быть удалён — тогда
в записи остаётся его email (`actor_email`).
"""

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils.translation import gettext_lazy as _


class AuditAction(models.TextChoices):
    LOGIN = "login", _("Вход")
    LOGOUT = "logout", _("Выход")
    LOGIN_FAILED = "login_failed", _("Неудачный вход")
    LOCKOUT = "lockout", _("Блокировка входа (подбор пароля)")
    NEW_IP = "new_ip", _("Вход сотрудника с нового IP")
    SESSION_EXPIRED = "session_expired", _("Выход по бездействию")
    MFA_ADDED = "mfa_added", _("2FA включена")
    MFA_REMOVED = "mfa_removed", _("2FA отключена")
    MFA_RESET = "mfa_reset", _("2FA: новые резервные коды")
    MFA_FAILED = "mfa_failed", _("2FA: неверный код")
    MFA_ADMIN_RESET = "mfa_admin_reset", _("2FA сброшена администратором")
    DOCUMENT_VIEW = "document_view", _("Просмотр документа")
    ORDER_STATUS = "order_status", _("Смена статуса заказа")
    ORDER_CREATED = "order_created", _("Заказ по телефону")
    ORDER_ASSIGNED = "order_assigned", _("Ответственный по заказу")
    ORDER_EDITED = "order_edited", _("Изменены условия заказа")
    EXPORT = "export", _("Выгрузка в Excel")
    PAYMENT = "payment", _("Платёж")
    VERIFICATION_APPROVED = "verification_approved", _("Верификация подтверждена")
    VERIFICATION_REJECTED = "verification_rejected", _("Верификация отклонена")
    TRUSTED_BADGE = "trusted_badge", _("Значок «Проверенный дилер»")
    USER_BLOCKED = "user_blocked", _("Пользователь заблокирован")
    USER_UNBLOCKED = "user_unblocked", _("Пользователь разблокирован")
    BLOCK_PROPOSED = "block_proposed", _("Предложена блокировка")
    CHECKLIST_SAVED = "checklist_saved", _("Сохранён чек-лист проверки")
    REVIEW_MODERATED = "review_moderated", _("Модерация оценки заказа")
    DEALER_LEVEL = "dealer_level", _("Уровень дилера изменён вручную")
    DISPUTE_RESOLVED = "dispute_resolved", _("Решение по спору дилера")
    ROLES_CHANGED = "roles_changed", _("Изменены роли/права")
    SETTINGS_CHANGED = "settings_changed", _("Изменены настройки")
    PAYMENT_REVERSAL = "payment_reversal", _("Сторно платежа")
    CASH_ENTRY = "cash_entry", _("Запись кассы")
    CASH_REVERSAL = "cash_reversal", _("Сторно записи кассы")
    CASH_SHIFT = "cash_shift", _("Кассовая смена")
    CASH_TRANSFER = "cash_transfer", _("Передача наличных")
    ACT_EXPORT = "act_export", _("Акт сверки")
    CLAIM = "claim", _("Претензия")


class ReadOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionDenied("Записи журнала нельзя изменять.")

    def delete(self):
        raise PermissionDenied("Записи журнала нельзя удалять.")


class AuditLog(models.Model):
    created_at = models.DateTimeField(_("когда"), auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("кто"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    actor_email = models.CharField(_("email"), max_length=254, blank=True)
    action = models.CharField(_("действие"), max_length=32, choices=AuditAction.choices, db_index=True)
    ip = models.GenericIPAddressField(_("IP"), null=True, blank=True)
    user_agent = models.CharField(_("браузер"), max_length=255, blank=True)
    object_type = models.CharField(_("тип объекта"), max_length=64, blank=True)
    object_id = models.CharField(_("id объекта"), max_length=64, blank=True)
    object_repr = models.CharField(_("объект"), max_length=200, blank=True)
    details = models.JSONField(_("подробности"), default=dict, blank=True)

    objects = ReadOnlyQuerySet.as_manager()

    class Meta:
        verbose_name = _("запись журнала")
        verbose_name_plural = _("журнал действий")
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["object_type", "object_id"])]

    def __str__(self):
        return f"{self.created_at:%d.%m.%Y %H:%M} {self.actor_email or '—'}: {self.get_action_display()}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionDenied("Записи журнала нельзя изменять.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Записи журнала нельзя удалять.")
