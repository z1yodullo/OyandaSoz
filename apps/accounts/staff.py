"""
Сотрудники команды: создание, роль, сброс 2FA (панель → «Настройки», только суперадмин).

Роль — одна из: Менеджер, Модератор (группы Django, права — `roles.py`) или Суперадмин (`is_superuser`).
Защита от ошибок: себе роль не меняют и 2FA не сбрасывают; последнего активного суперадмина не понижают.
Все изменения ролей пишутся в журнал (сигналы apps.audit + явные записи здесь).
"""

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.contrib.auth.models import Group
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.audit.models import AuditAction
from apps.audit.services import log_action

from .models import User
from .roles import MANAGER_GROUP, MODERATOR_GROUP


class StaffError(Exception):
    """Недопустимое действие с сотрудником."""


ROLE_MANAGER = "manager"
ROLE_MODERATOR = "moderator"
ROLE_SUPERADMIN = "superadmin"
ROLE_CHOICES = [
    (ROLE_MANAGER, gettext_lazy("Менеджер")),
    (ROLE_MODERATOR, gettext_lazy("Модератор")),
    (ROLE_SUPERADMIN, gettext_lazy("Суперадмин")),
]
ROLE_GROUPS = {ROLE_MANAGER: MANAGER_GROUP, ROLE_MODERATOR: MODERATOR_GROUP}


def role_of(user) -> str:
    if user.is_superuser:
        return ROLE_SUPERADMIN
    names = set(user.groups.values_list("name", flat=True))
    for role, group in ROLE_GROUPS.items():
        if group in names:
            return role
    return ""


def role_label(user) -> str:
    return dict(ROLE_CHOICES).get(role_of(user), _("без роли"))


def has_mfa(user) -> bool:
    return Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()


def staff_queryset():
    return User.objects.filter(is_staff=True).prefetch_related("groups").order_by("-is_active", "first_name", "email")


def _other_active_superusers(user) -> bool:
    return User.objects.filter(is_superuser=True, is_active=True).exclude(pk=user.pk).exists()


def _apply_role(user, role: str):
    if role not in dict(ROLE_CHOICES):
        raise StaffError(_("Неизвестная роль."))
    user.is_staff = True
    user.is_superuser = role == ROLE_SUPERADMIN
    user.save(update_fields=["is_staff", "is_superuser"])
    groups = [] if role == ROLE_SUPERADMIN else [_role_group(ROLE_GROUPS[role])]
    user.groups.set(groups)


def _role_group(name: str) -> Group:
    """Группа роли; если её ещё нет (свежая база без setup_roles) — создаём все группы с правами."""
    group = Group.objects.filter(name=name).first()
    if group is None:
        from io import StringIO

        from django.core.management import call_command

        call_command("setup_roles", stdout=StringIO(), stderr=StringIO())
        group = Group.objects.get(name=name)
    return group


@transaction.atomic
def create_staff(actor, *, email, first_name, last_name, phone, role, password) -> User:
    """
    Новый сотрудник: пароль задаёт суперадмин (проверка — валидаторы для сотрудников, ≥12 символов),
    email сразу подтверждён. При первом входе сотрудник подключит 2FA (иначе дальше /accounts/ не пустит).
    """
    if not actor.is_superuser:
        raise StaffError(_("Сотрудников добавляет только суперадмин."))
    email = email.strip().lower()
    if User.objects.filter(email__iexact=email).exists():
        raise StaffError(_("Пользователь с таким email уже есть."))
    user = User(email=email, first_name=first_name, last_name=last_name, phone=phone, is_staff=True)
    user.set_password(password)
    user.save()
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    _apply_role(user, role)
    log_action(AuditAction.ROLES_CHANGED, actor=actor, obj=user, created=True, role=role)
    return user


@transaction.atomic
def set_role(actor, user, role: str) -> User:
    if not actor.is_superuser:
        raise StaffError(_("Роли меняет только суперадмин."))
    if user.pk == actor.pk:
        raise StaffError(_("Свою роль изменить нельзя — попросите другого суперадмина."))
    if user.is_superuser and role != ROLE_SUPERADMIN and not _other_active_superusers(user):
        raise StaffError(_("Это последний суперадмин — сначала назначьте другого."))
    previous = role_of(user)
    _apply_role(user, role)
    log_action(AuditAction.ROLES_CHANGED, actor=actor, obj=user, role={"было": previous, "стало": role})
    return user


def reset_mfa(actor, user, *, via="panel") -> int:
    """Сброс 2FA (потерян телефон): сотрудник при следующем входе подключит приложение заново."""
    if actor is not None and not actor.is_superuser:
        raise StaffError(_("2FA сбрасывает только суперадмин."))
    if actor is not None and user.pk == actor.pk:
        raise StaffError(_("Свою 2FA сбросить нельзя — попросите другого суперадмина."))
    deleted, _details = Authenticator.objects.filter(user=user).delete()
    log_action(AuditAction.MFA_ADMIN_RESET, actor=actor, obj=user, removed=deleted, via=via)
    return deleted
