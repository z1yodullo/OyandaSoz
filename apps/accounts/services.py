"""
Бизнес-логика верификации и значка «Проверенный дилер».

Переходы статусов:
    не отправлено / отклонено --submit--> на проверке --approve--> подтверждено
    на проверке --reject (с причиной)--> отклонено
    подтверждено --паспорт просрочен (задача раз в день)--> отклонено

Подтвердить можно только при полностью отмеченном чек-листе (verification.py).
Значок «Проверенный дилер» — только при полностью отмеченном чек-листе выезда на склад.
"""

import logging

from django.apps import apps as django_apps
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import DealerProfile, SupplierProfile, VerificationDocument, VerificationStatus
from .verification import (
    WAREHOUSE_VISIT_CHECKLIST,
    AutoCheckStatus,
    checklist_for,
    get_provider,
    missing_items,
)

logger = logging.getLogger(__name__)


class VerificationError(Exception):
    """Недопустимое действие с верификацией."""


def _admin_url(profile) -> str:
    """Ссылка для команды — карточка проверки в панели управления."""
    kind = "dealer" if isinstance(profile, DealerProfile) else "supplier"
    return reverse("panel:verification_detail", args=[kind, profile.pk])


def _notify_verifiers(title, url=""):
    """Уведомление тем, кто проверяет документы (раздел «Верификация»), а не всей команде."""
    from .permissions import team_with_perm

    for staff in team_with_perm("panel.section_verification"):
        notify(staff, NotificationKind.VERIFICATION, title, url=url)


@transaction.atomic
def submit_verification(profile, documents):
    """
    Отправляет профиль на проверку.

    `documents` — список пар (doc_type, uploaded_file). Данные профиля (название фирмы,
    ИНН и т.д.) уже должны быть заполнены формой.
    """
    if not profile.can_submit:
        raise VerificationError(_("Документы уже на проверке или подтверждены."))
    if not documents:
        raise VerificationError(_("Загрузите документы."))

    for doc_type, uploaded in documents:
        VerificationDocument.objects.create(
            user=profile.user,
            doc_type=doc_type,
            file=uploaded,
            original_name=getattr(uploaded, "name", "")[:255],
        )

    profile.verification_status = VerificationStatus.PENDING
    profile.submitted_at = timezone.now()
    profile.rejection_reason = ""
    profile.reviewed_at = None
    profile.reviewed_by = None
    # новые документы — проверяем заново: чек-лист и онлайн-проверку сбрасываем
    for name, _label in checklist_for(profile):
        setattr(profile, name, False)
    profile.auto_check_status = AutoCheckStatus.NOT_RUN
    profile.auto_check_message = ""
    profile.auto_checked_at = None
    profile.save()

    # онлайн-проверка (если подключена) может ходить во внешний сервис — в фоне
    from .tasks import run_auto_check

    model_label = profile._meta.label_lower
    transaction.on_commit(lambda: run_auto_check.delay(model_label, profile.pk))

    _notify_verifiers(_("Новая заявка на верификацию: %(user)s") % {"user": profile.user}, url=_admin_url(profile))
    return profile


def run_auto_check(profile):
    """
    Запускает онлайн-проверку через провайдер и сохраняет результат в профиль.
    Сбой сервиса не ломает верификацию: пишем статус «ошибка», админ проверяет вручную.
    """
    try:
        result = get_provider().check(profile)
        status, message = result.status, result.message
    except Exception as exc:  # noqa: BLE001 — внешний сервис может упасть как угодно
        logger.exception("Онлайн-проверка профиля %s упала", profile.pk)
        status, message = AutoCheckStatus.ERROR, str(exc)[:500]
    profile.auto_check_status = status
    profile.auto_check_message = message
    profile.auto_checked_at = timezone.now()
    profile.save(update_fields=["auto_check_status", "auto_check_message", "auto_checked_at", "updated_at"])
    return profile


def run_auto_check_by_label(model_label: str, pk: int):
    model = django_apps.get_model(model_label)
    profile = model.objects.filter(pk=pk).first()
    if profile is not None:
        run_auto_check(profile)


def passport_expired(profile, today=None) -> bool:
    """Паспорт просрочен, если дата «действителен до» уже прошла (сам последний день — ещё действует)."""
    expires = getattr(profile, "passport_expires_at", None)
    return bool(expires and expires < (today or timezone.localdate()))


@transaction.atomic
def approve_verification(profile, reviewer):
    if profile.verification_status != VerificationStatus.PENDING:
        raise VerificationError(_("Подтвердить можно только профиль на проверке."))
    missing = missing_items(profile, checklist_for(profile))
    if missing:
        raise VerificationError(
            _("Отметьте все пункты чек-листа: %(items)s.") % {"items": "; ".join(missing)}
        )
    if passport_expired(profile):
        raise VerificationError(_("Срок действия паспорта истёк — подтвердить нельзя."))
    profile.verification_status = VerificationStatus.APPROVED
    profile.rejection_reason = ""
    profile.reviewed_at = timezone.now()
    profile.reviewed_by = reviewer
    profile.save()
    log_action(AuditAction.VERIFICATION_APPROVED, actor=reviewer, obj=profile.user)
    notify(
        profile.user,
        NotificationKind.VERIFICATION,
        _("Верификация подтверждена"),
        _("Ваши документы проверены. Теперь вам доступны все возможности платформы."),
        url=reverse("accounts:verification"),
        email=True,
    )
    return profile


@transaction.atomic
def reject_verification(profile, reviewer, reason: str):
    reason = (reason or "").strip()
    if not reason:
        raise VerificationError(_("Укажите причину отклонения."))
    if profile.verification_status != VerificationStatus.PENDING:
        raise VerificationError(_("Отклонить можно только профиль на проверке."))
    profile.verification_status = VerificationStatus.REJECTED
    profile.rejection_reason = reason
    profile.reviewed_at = timezone.now()
    profile.reviewed_by = reviewer
    profile.save()
    log_action(AuditAction.VERIFICATION_REJECTED, actor=reviewer, obj=profile.user, reason=reason)
    notify(
        profile.user,
        NotificationKind.VERIFICATION,
        _("Верификация отклонена"),
        _("Причина: %(reason)s. Исправьте данные и отправьте документы повторно.")
        % {"reason": reason},
        url=reverse("accounts:verification"),
        email=True,
    )
    return profile


@transaction.atomic
def grant_trusted_badge(dealer: DealerProfile, staff_user):
    """Значок «Проверенный дилер» — только подтверждённому дилеру (после выезда на склад)."""
    if not dealer.is_verified:
        raise VerificationError(_("Сначала подтвердите документы дилера."))
    missing = missing_items(dealer, WAREHOUSE_VISIT_CHECKLIST)
    if missing:
        raise VerificationError(
            _("Заполните чек-лист выезда на склад: %(items)s.") % {"items": "; ".join(missing)}
        )
    if not dealer.visited_at:
        raise VerificationError(_("Укажите дату выезда на склад."))
    dealer.is_trusted = True
    dealer.trusted_at = timezone.now()
    dealer.trusted_by = staff_user
    dealer.save(update_fields=["is_trusted", "trusted_at", "trusted_by", "updated_at"])
    log_action(AuditAction.TRUSTED_BADGE, actor=staff_user, obj=dealer.user, granted=True)
    notify(
        dealer.user,
        NotificationKind.VERIFICATION,
        _("Вам выдан значок «Проверенный дилер»"),
        _("Ваши товары теперь показываются выше в результатах подбора."),
        email=True,
    )
    return dealer


@transaction.atomic
def revoke_trusted_badge(dealer: DealerProfile, staff_user):
    dealer.is_trusted = False
    dealer.trusted_at = None
    dealer.trusted_by = None
    dealer.save(update_fields=["is_trusted", "trusted_at", "trusted_by", "updated_at"])
    log_action(AuditAction.TRUSTED_BADGE, actor=staff_user, obj=dealer.user, granted=False)
    return dealer


def expire_outdated_passports(today=None) -> int:
    """
    Снимает верификацию у снабженцев с просроченным паспортом и уведомляет их
    (на сайте и по email). Запускается задачей Celery Beat раз в день.
    Возвращает число снятых верификаций.
    """
    today = today or timezone.localdate()
    reason = _("Срок действия паспорта истёк. Загрузите действующий паспорт и отправьте документы повторно.")
    profiles = SupplierProfile.objects.filter(
        verification_status=VerificationStatus.APPROVED, passport_expires_at__lt=today
    ).select_related("user")
    count = 0
    for profile in profiles:
        with transaction.atomic():
            profile.verification_status = VerificationStatus.REJECTED
            profile.rejection_reason = reason
            profile.reviewed_at = timezone.now()
            profile.reviewed_by = None  # снято автоматически
            profile.check_passport_valid = False
            profile.save(
                update_fields=[
                    "verification_status", "rejection_reason", "reviewed_at",
                    "reviewed_by", "check_passport_valid", "updated_at",
                ]
            )
            notify(
                profile.user,
                NotificationKind.VERIFICATION,
                _("Верификация снята: паспорт просрочен"),
                reason,
                url=reverse("accounts:verification"),
                email=True,
            )
        count += 1
    return count


# --- Чек-листы (панель управления) ---------------------------------------------------------


@transaction.atomic
def save_checklist(profile, values: dict, staff):
    """Отметки чек-листа проверки документов. Только пока профиль на проверке."""
    if profile.verification_status != VerificationStatus.PENDING:
        raise VerificationError(_("Чек-лист можно менять, пока профиль на проверке."))
    names = [name for name, _label in checklist_for(profile)]
    for name in names:
        setattr(profile, name, bool(values.get(name)))
    profile.save(update_fields=[*names, "updated_at"])
    log_action(AuditAction.CHECKLIST_SAVED, actor=staff, obj=profile.user,
               **{name: bool(values.get(name)) for name in names})
    return profile


@transaction.atomic
def save_warehouse_visit(dealer: DealerProfile, values: dict, staff, *, visited_at=None, notes=""):
    """Чек-лист выезда на склад, дата и заметки. Значок выдаёт отдельно grant_trusted_badge."""
    names = [name for name, _label in WAREHOUSE_VISIT_CHECKLIST]
    for name in names:
        setattr(dealer, name, bool(values.get(name)))
    dealer.visited_at = visited_at
    dealer.visit_notes = notes or ""
    dealer.save(update_fields=[*names, "visited_at", "visit_notes", "updated_at"])
    log_action(AuditAction.CHECKLIST_SAVED, actor=staff, obj=dealer.user, visit=True, visited_at=visited_at,
               **{name: bool(values.get(name)) for name in names})
    return dealer


# --- Блокировка пользователей -----------------------------------------------------------------


def _check_block_rights(user, staff):
    from .permissions import can_block_users

    if not can_block_users(staff):
        raise VerificationError(_("Блокируют модератор или суперадмин."))
    if user.pk == staff.pk:
        raise VerificationError(_("Нельзя заблокировать самого себя."))
    if (user.is_staff or user.is_superuser) and not staff.is_superuser:
        raise VerificationError(_("Сотрудника может заблокировать только суперадмин."))


@transaction.atomic
def block_user(user, staff, reason: str):
    """
    Блокировка: вход закрыт (is_active=False), открытые сессии перестают работать, товары дилера
    пропадают из каталога (Listing.published). Причину пользователь увидит при попытке входа.
    """
    reason = (reason or "").strip()
    if not reason:
        raise VerificationError(_("Укажите причину блокировки."))
    _check_block_rights(user, staff)
    if not user.is_active:
        raise VerificationError(_("Пользователь уже заблокирован."))
    user.is_active = False
    user.blocked_reason = reason
    user.blocked_at = timezone.now()
    user.blocked_by = staff
    user._audit_details = {"reason": reason}  # причина — в журнал (сигнал audit)
    user.save(update_fields=["is_active", "blocked_reason", "blocked_at", "blocked_by"])
    notify(
        user,
        NotificationKind.SYSTEM,
        _("Ваш аккаунт заблокирован"),
        _("Причина: %(reason)s. Если это ошибка — напишите нам на почту.") % {"reason": reason},
        email=True,
    )
    return user


@transaction.atomic
def unblock_user(user, staff):
    _check_block_rights(user, staff)
    if user.is_active:
        raise VerificationError(_("Пользователь не заблокирован."))
    previous = user.blocked_reason
    user.is_active = True
    user.blocked_reason = ""
    user.blocked_at = None
    user.blocked_by = None
    user._audit_details = {"previous_reason": previous}
    user.save(update_fields=["is_active", "blocked_reason", "blocked_at", "blocked_by"])
    notify(user, NotificationKind.SYSTEM, _("Ваш аккаунт разблокирован"), _("Вы снова можете войти на сайт."), email=True)
    return user


def propose_block(user, staff, reason: str):
    """Менеджер не блокирует сам: предлагает с причиной — решают модераторы (и суперадмин)."""
    from .permissions import team_with_perm

    reason = (reason or "").strip()
    if not reason:
        raise VerificationError(_("Укажите, почему нужно заблокировать."))
    if not user.is_active:
        raise VerificationError(_("Пользователь уже заблокирован."))
    log_action(AuditAction.BLOCK_PROPOSED, actor=staff, obj=user, reason=reason)
    url = reverse("panel:user_detail", args=[user.pk])
    for moderator in team_with_perm("panel.block_users"):
        if moderator.pk == staff.pk:
            continue
        notify(
            moderator,
            NotificationKind.SYSTEM,
            _("Предлагают заблокировать: %(user)s") % {"user": user},
            _("%(staff)s: %(reason)s") % {"staff": staff.get_full_name() or staff.email, "reason": reason},
            url=url,
        )
