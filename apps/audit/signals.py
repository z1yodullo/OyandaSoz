"""
Журнал по сигналам: входы и выходы, подбор пароля, 2FA, роли и права, блокировка, настройки.

Подозрительное (блокировка после подбора пароля, вход сотрудника с нового IP) — ещё и
уведомление суперадминам на сайте и по email.
"""

from allauth.mfa import signals as mfa_signals
from axes.signals import user_locked_out
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.cache import cache
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.dispatch import receiver

from apps.core.net import get_client_ip

from .models import AuditAction, AuditLog
from .services import log_action

User = get_user_model()

# одно уведомление о блокировке на пару (логин, IP) за это время — без спама при каждой попытке
LOCKOUT_NOTIFY_TTL = 30 * 60


def notify_superadmins(title, text):
    from apps.notifications.models import NotificationKind
    from apps.notifications.services import notify

    for admin in User.objects.filter(is_superuser=True, is_active=True):
        notify(admin, NotificationKind.SYSTEM, title, text, email=True)


# --- Вход и выход ----------------------------------------------------------------------------


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    ip = get_client_ip(request) if request is not None else ""
    if user.is_staff and ip:
        previous = AuditLog.objects.filter(actor=user, action=AuditAction.LOGIN)
        if previous.exists() and not previous.filter(ip=ip).exists():
            log_action(AuditAction.NEW_IP, actor=user, request=request)
            notify_superadmins(
                "Вход сотрудника с нового IP",
                f"{user.email} вошёл с адреса {ip}, с которого раньше не входил. "
                "Если это не он — смените ему пароль и сбросьте 2FA.",
            )
    log_action(AuditAction.LOGIN, actor=user, request=request)


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        log_action(AuditAction.LOGOUT, actor=user, request=request)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    login = credentials.get("email") or credentials.get("username") or credentials.get("login") or ""
    log_action(AuditAction.LOGIN_FAILED, request=request, login=str(login)[:254])


@receiver(user_locked_out)
def on_locked_out(sender, request, username, ip_address, **kwargs):
    log_action(AuditAction.LOCKOUT, request=request, login=username or "", ip=ip_address)
    if cache.add(f"audit:lockout:{username}:{ip_address}", 1, LOCKOUT_NOTIFY_TTL):
        notify_superadmins(
            "Подбор пароля: вход заблокирован",
            f"Слишком много неудачных попыток входа для «{username or '—'}» с адреса {ip_address}. "
            "Вход для этой пары заблокирован на 30 минут.",
        )


# --- 2FA -------------------------------------------------------------------------------------


@receiver(mfa_signals.authenticator_added)
def on_mfa_added(sender, request, user, authenticator, **kwargs):
    log_action(AuditAction.MFA_ADDED, actor=user, request=request, type=authenticator.type)


@receiver(mfa_signals.authenticator_removed)
def on_mfa_removed(sender, request, user, authenticator, **kwargs):
    log_action(AuditAction.MFA_REMOVED, actor=user, request=request, type=authenticator.type)


@receiver(mfa_signals.authenticator_reset)
def on_mfa_reset(sender, request, user, authenticator, **kwargs):
    log_action(AuditAction.MFA_RESET, actor=user, request=request, type=authenticator.type)


@receiver(mfa_signals.authentication_failed)
def on_mfa_failed(sender, request, user, authenticator=None, **kwargs):
    log_action(AuditAction.MFA_FAILED, actor=user, request=request)


# --- Роли, права, блокировка -------------------------------------------------------------------

_WATCHED_FLAGS = ("is_staff", "is_superuser", "is_active")


@receiver(pre_save, sender=User)
def remember_flags(sender, instance, raw=False, **kwargs):
    if raw or instance.pk is None:
        instance._audit_old_flags = None
        return
    instance._audit_old_flags = (
        User.objects.filter(pk=instance.pk).values(*_WATCHED_FLAGS).first()
    )


@receiver(post_save, sender=User)
def log_flag_changes(sender, instance, created, **kwargs):
    old = getattr(instance, "_audit_old_flags", None)
    if created or not old:
        return
    if old["is_active"] != instance.is_active:
        action = AuditAction.USER_UNBLOCKED if instance.is_active else AuditAction.USER_BLOCKED
        log_action(action, obj=instance, **getattr(instance, "_audit_details", {}))
    changed = {
        flag: {"было": old[flag], "стало": getattr(instance, flag)}
        for flag in ("is_staff", "is_superuser")
        if old[flag] != getattr(instance, flag)
    }
    if changed:
        log_action(AuditAction.ROLES_CHANGED, obj=instance, **changed)


@receiver(m2m_changed, sender=User.groups.through)
def log_group_changes(sender, instance, action, reverse, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "post_clear"):
        return
    from django.contrib.auth.models import Group

    if reverse:  # group.user_set.add(...) — instance — это группа
        for user in User.objects.filter(pk__in=pk_set or []):
            log_action(AuditAction.ROLES_CHANGED, obj=user, **{action: [instance.name]})
        return
    names = list(Group.objects.filter(pk__in=pk_set or []).values_list("name", flat=True))
    log_action(AuditAction.ROLES_CHANGED, obj=instance, **{action: names})


# --- Настройки ---------------------------------------------------------------------------------


def _connect_settings_signals():
    from apps.catalog.models import Category
    from apps.core.models import PlatformSettings

    @receiver(post_save, sender=PlatformSettings, weak=False)
    def log_platform_settings(sender, instance, created=False, raw=False, **kwargs):
        if raw or created:
            return
        log_action(
            AuditAction.SETTINGS_CHANGED,
            obj=instance,
            default_markup_percent=instance.default_markup_percent,
            default_prepayment_percent=instance.default_prepayment_percent,
        )

    @receiver(pre_save, sender=Category, weak=False)
    def log_category_markup(sender, instance, raw=False, **kwargs):
        if raw or instance.pk is None:
            return
        old = Category.objects.filter(pk=instance.pk).values_list("markup_percent", flat=True).first()
        if old != instance.markup_percent:
            log_action(
                AuditAction.SETTINGS_CHANGED,
                obj=instance,
                markup_percent={"было": old, "стало": instance.markup_percent},
            )


_connect_settings_signals()
