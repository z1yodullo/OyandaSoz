"""
Защита сайта и рабочих мест команды.

- `StaffSecurityMiddleware`:
  доступ к /panel/ и админке только с разрешённых IP (если список задан),
  выход сотрудника после бездействия,
  обязательная 2FA для сотрудников (без неё — только страницы /accounts/: настройка 2FA, выход).
- `AdminCSPMiddleware` — для админки (django-unfold на Alpine.js) политика CSP мягче, чем для сайта.
- `StaffMinimumLengthValidator` — пароль сотрудника не короче STAFF_PASSWORD_MIN_LENGTH.
- `rate_limit()` — ограничение частоты запросов (django-ratelimit), лимиты — в settings.RATE_LIMITS.
- `admin_has_permission` / `admin_login` — доступ в Django admin.
"""

import time
from urllib.parse import urlencode

from allauth.account.internal.flows.login import get_authentication_records
from allauth.mfa.models import Authenticator
from csp.constants import SELF, UNSAFE_EVAL, UNSAFE_INLINE
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django_ratelimit.decorators import ratelimit

from .net import get_client_ip, ip_in_list

LAST_ACTIVITY_KEY = "staff_last_activity"
# пути, куда сотрудник без 2FA всё-таки может зайти: настройка 2FA, выход, статика
MFA_EXEMPT_PREFIXES = ("/accounts/", "/static/", "/media/", "/healthz/", "/i18n/")


def admin_prefix() -> str:
    return "/" + settings.ADMIN_URL.strip("/") + "/"


def protected_prefixes() -> tuple[str, ...]:
    """Рабочие места команды: панель управления и Django admin."""
    return ("/panel/", admin_prefix())


def has_totp(user) -> bool:
    return Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()


def session_passed_mfa(request) -> bool:
    """Вход в этой сессии подтверждён кодом 2FA (запись allauth о способах входа)."""
    return any(r.get("method") == "mfa" for r in get_authentication_records(request, request.user))


def _login_redirect(request):
    return redirect(f"{reverse('account_login')}?{urlencode({'next': request.get_full_path()})}")


class StaffSecurityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path

        allowed_ips = settings.PANEL_ALLOWED_IPS
        if allowed_ips and path.startswith(protected_prefixes()):
            if not ip_in_list(get_client_ip(request), allowed_ips):
                raise Http404  # не раскрываем, что здесь что-то есть

        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_staff:
            return self.get_response(request)

        # выход по бездействию
        now = time.time()
        last = request.session.get(LAST_ACTIVITY_KEY)
        if last is not None and now - last > settings.STAFF_IDLE_TIMEOUT:
            from apps.audit.models import AuditAction
            from apps.audit.services import log_action

            log_action(AuditAction.SESSION_EXPIRED, actor=user, request=request)
            logout(request)
            minutes = settings.STAFF_IDLE_TIMEOUT // 60
            messages.info(
                request,
                ngettext(
                    "Вы не работали %(n)s минуту — для безопасности выполнен выход. Войдите снова.",
                    "Вы не работали %(n)s минут — для безопасности выполнен выход. Войдите снова.",
                    minutes,
                )
                % {"n": minutes},
            )
            return _login_redirect(request)
        if last is None or now - last > 30:  # не сохраняем сессию на каждый запрос
            request.session[LAST_ACTIVITY_KEY] = now

        # обязательная 2FA
        if settings.STAFF_MFA_REQUIRED and not path.startswith(MFA_EXEMPT_PREFIXES):
            if not has_totp(user):
                messages.warning(
                    request,
                    _("Для сотрудников двухфакторная защита обязательна. "
                      "Подключите приложение-аутентификатор (Google Authenticator и т.п.)."),
                )
                return redirect("mfa_activate_totp")
            if not session_passed_mfa(request):
                # 2FA включена, но этот вход прошёл без кода (например, сессия старше 2FA) — входим заново
                logout(request)
                messages.warning(request, _("Войдите заново и подтвердите вход кодом из приложения."))
                return _login_redirect(request)

        return self.get_response(request)


class AdminCSPMiddleware:
    """
    Админка (django-unfold) использует Alpine.js и inline-стили — для неё разрешаем их.
    Сайт и панель управления живут со строгой политикой (скрипты только свои + nonce).
    Ставится в MIDDLEWARE ПОСЛЕ csp.middleware.CSPMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith(admin_prefix()):
            response._csp_replace = {
                "script-src": [SELF, UNSAFE_INLINE, UNSAFE_EVAL],
                "style-src": [SELF, UNSAFE_INLINE],
            }
        return response


# --- Django admin -------------------------------------------------------------------------------


def admin_has_permission(request) -> bool:
    """
    Пускаем в Django admin активного сотрудника. Когда работа команды переедет в /panel/,
    ADMIN_SUPERUSER_ONLY=True оставит админку только суперадмину. 2FA проверяет middleware.
    """
    user = request.user
    if not (user.is_active and user.is_staff):
        return False
    return user.is_superuser or not settings.ADMIN_SUPERUSER_ONLY


def admin_login(request, extra_context=None):
    """Своей формы входа у админки нет: вход один на весь сайт (allauth: пароль + 2FA + axes)."""
    if request.user.is_authenticated:
        raise PermissionDenied  # вошёл, но прав на админку нет — не уходим в цикл редиректов
    next_url = request.GET.get("next") or admin_prefix()
    return redirect(f"{reverse('account_login')}?{urlencode({'next': next_url})}")


# --- Пароли -------------------------------------------------------------------------------------


class StaffMinimumLengthValidator:
    """Сотрудникам (is_staff) — длинный пароль. Клиентам хватает стандартного MinimumLengthValidator."""

    def __init__(self, min_length=12):
        self.min_length = min_length

    def validate(self, password, user=None):
        if user is not None and getattr(user, "is_staff", False) and len(password) < self.min_length:
            raise ValidationError(
                _("Пароль сотрудника должен содержать не меньше %(n)s символов.") % {"n": self.min_length},
                code="staff_password_too_short",
            )

    def get_help_text(self):
        return _("Для сотрудников пароль — не меньше %(n)s символов.") % {"n": self.min_length}


# --- Частота запросов ---------------------------------------------------------------------------


def rate_limit(name: str, method="POST", key="user_or_ip"):
    """
    Декоратор вьюхи: лимит `settings.RATE_LIMITS[name]` (например "30/m").
    Лимит читается при каждом запросе — его можно менять в настройках/тестах. Нет лимита — нет проверки.
    """

    def rate(group, request):
        return settings.RATE_LIMITS.get(name)

    return ratelimit(group=f"oyandasoz:{name}", key=key, rate=rate, method=method, block=True)


def ratelimited_view(request, exception=None):
    return render(request, "429.html", status=429)


def admin_environment(request):
    """Плашка в шапке админки: напоминает, что это запасной инструмент, а не рабочее место."""
    if settings.DEBUG:
        return [_("Разработка"), "warning"]
    return [_("Только для суперадмина"), "danger"] if settings.ADMIN_SUPERUSER_ONLY else [_("Админка"), "info"]
