"""
Этап 1 панели: защита. 2FA для сотрудников, подбор пароля (axes), пароли, сессии, журнал действий,
временные ссылки на документы, CSP, лимиты запросов, доступ по IP, Django admin на своём адресе.
"""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import format_hotp_value, hotp_value
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.checks import run_checks
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from freezegun import freeze_time

from apps.accounts.documents import document_url
from apps.accounts.models import VerificationDocument
from apps.accounts.services import reject_verification, submit_verification
from apps.audit.models import AuditAction, AuditLog
from apps.core.models import PlatformSettings
from apps.notifications.models import Notification
from apps.orders import services as order_services
from apps.orders.models import OrderStatus

from .conftest import enable_totp
from .factories import PASSWORD, ListingFactory, StaffFactory, SupplierFactory, image_file, verified_supplier

pytestmark = pytest.mark.django_db

LOGIN = "account_login"


def _verified_email(user):
    EmailAddress.objects.update_or_create(user=user, email=user.email, defaults={"verified": True, "primary": True})
    return user


def _totp_code(secret: str) -> str:
    import time

    return format_hotp_value(hotp_value(secret, int(time.time()) // 30))


def _actions(**filters):
    return list(AuditLog.objects.filter(**filters).values_list("action", flat=True))


# --- 2FA для сотрудников ---------------------------------------------------------------------------


def test_staff_without_2fa_is_sent_to_setup(raw_client, django_capture_on_commit_callbacks):
    staff = _verified_email(StaffFactory())
    raw_client.post(reverse(LOGIN), {"login": staff.email, "password": PASSWORD})  # вход по паролю
    response = raw_client.get(reverse("panel:dashboard"))
    assert response.status_code == 302 and response["Location"] == reverse("mfa_activate_totp")
    # перед подключением 2FA allauth просит ещё раз ввести пароль (защита от чужой сессии)
    page = raw_client.get(reverse("mfa_activate_totp"))
    assert page.status_code == 302 and reverse("account_reauthenticate") in page["Location"]
    raw_client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    # затем — страница с QR-кодом для Google Authenticator
    page = raw_client.get(reverse("mfa_activate_totp"))
    assert page.status_code == 200 and "data:image/svg+xml" in page.content.decode()
    secret = page.context["form"].secret
    with django_capture_on_commit_callbacks(execute=True):  # сигнал allauth — после коммита
        response = raw_client.post(reverse("mfa_activate_totp"), {"code": _totp_code(secret)})
    assert response.status_code == 302
    assert Authenticator.objects.filter(user=staff, type=Authenticator.Type.TOTP).exists()
    assert AuditAction.MFA_ADDED in _actions(actor=staff)
    # резервные коды созданы вместе с TOTP
    assert Authenticator.objects.filter(user=staff, type=Authenticator.Type.RECOVERY_CODES).exists()


def test_staff_without_2fa_has_no_admin(raw_client):
    raw_client.force_login(StaffFactory(is_superuser=True))
    response = raw_client.get(reverse("admin:index"))
    assert response.status_code == 302 and response["Location"] == reverse("mfa_activate_totp")


def test_session_without_2fa_code_is_logged_out(raw_client):
    staff = StaffFactory()
    enable_totp(staff)
    raw_client.force_login(staff)  # 2FA подключена, но этот вход прошёл без кода
    response = raw_client.get(reverse("panel:dashboard"))
    assert response.status_code == 302 and reverse(LOGIN) in response["Location"]
    assert "_auth_user_id" not in raw_client.session


def test_clients_do_not_need_2fa(raw_client, supplier):
    raw_client.force_login(supplier)
    assert raw_client.get(reverse("accounts:profile")).status_code == 200


def test_full_staff_login_with_totp_code(raw_client, manager):
    staff = _verified_email(manager)
    secret = enable_totp(staff)
    response = raw_client.post(reverse(LOGIN), {"login": staff.email, "password": PASSWORD})
    assert response.status_code == 302 and response["Location"] == reverse("mfa_authenticate")
    assert "_auth_user_id" not in raw_client.session  # без кода ещё не вошёл

    response = raw_client.post(reverse("mfa_authenticate"), {"code": _totp_code(secret)})
    assert response.status_code == 302
    assert raw_client.get(reverse("panel:dashboard")).status_code == 200
    assert AuditAction.LOGIN in _actions(actor=staff)


def test_reset_staff_mfa_command(capsys):
    staff = StaffFactory()
    enable_totp(staff)
    call_command("reset_staff_mfa", staff.email)
    assert not Authenticator.objects.filter(user=staff).exists()
    assert AuditAction.MFA_ADMIN_RESET in _actions(object_id=str(staff.pk))


# --- Django admin -------------------------------------------------------------------------------


def test_admin_lives_on_secret_url(client, superuser):
    assert reverse("admin:index") == "/secret-admin/"
    client.force_login(superuser)
    assert client.get("/admin/").status_code == 404
    assert client.get(reverse("admin:index")).status_code == 200


def test_admin_login_goes_through_site_login(raw_client):
    response = raw_client.get(reverse("admin:index"), follow=True)
    final_url, _status = response.redirect_chain[-1]
    assert final_url.startswith(reverse(LOGIN))  # своей формы входа (в обход 2FA и axes) у админки нет


def test_admin_superuser_only_switch(client, manager, settings):
    settings.ADMIN_SUPERUSER_ONLY = True
    client.force_login(manager)
    response = client.get(reverse("admin:index"), follow=True)
    assert response.status_code == 403


# --- Подбор пароля ------------------------------------------------------------------------------


def test_lockout_after_five_failures(raw_client, superuser):
    user = _verified_email(SupplierFactory())
    url = reverse(LOGIN)
    start = timezone.now()
    with freeze_time(start) as frozen:
        for _ in range(5):
            raw_client.post(url, {"login": user.email, "password": "wrong-password"})

        # через 10 минут даже верный пароль не пускает — блокировка axes на 30 минут
        frozen.move_to(start + timedelta(minutes=10))
        response = raw_client.post(url, {"login": user.email, "password": PASSWORD})
        assert response.status_code == 429
        assert "Слишком много неудачных попыток" in response.content.decode()
        assert "_auth_user_id" not in raw_client.session

        frozen.move_to(start + timedelta(minutes=41))
        response = raw_client.post(url, {"login": user.email, "password": PASSWORD})
        assert response.status_code == 302 and "_auth_user_id" in raw_client.session

    assert _actions(action=AuditAction.LOGIN_FAILED).count(AuditAction.LOGIN_FAILED) >= 5
    assert AuditAction.LOCKOUT in _actions()
    # суперадмину — одно уведомление о подборе пароля
    assert Notification.objects.filter(recipient=superuser, title__startswith="Подбор пароля").count() == 1


# --- Пароли -------------------------------------------------------------------------------------


def test_staff_password_min_12_chars():
    staff = StaffFactory()
    with pytest.raises(ValidationError):
        validate_password("Kx9#mPq2wL", user=staff)  # 10 символов
    validate_password("Kx9#mPq2wLz7", user=staff)  # 12 — достаточно
    validate_password("Kx9#mPq2", user=SupplierFactory())  # клиенту хватает 8


# --- Сессии -------------------------------------------------------------------------------------


def test_staff_logged_out_after_30_minutes_idle(client, manager):
    url = reverse("panel:dashboard")
    start = timezone.now()
    with freeze_time(start) as frozen:
        client.force_login(manager)
        assert client.get(url).status_code == 200
        frozen.move_to(start + timedelta(minutes=29))
        assert client.get(url).status_code == 200  # активность продлевает сессию
        frozen.move_to(start + timedelta(minutes=29 + 31))
        response = client.get(url)
    assert response.status_code == 302 and reverse(LOGIN) in response["Location"]
    assert AuditAction.SESSION_EXPIRED in _actions(actor=manager)


def test_client_session_not_limited_by_idle_timeout(client, supplier):
    start = timezone.now()
    with freeze_time(start) as frozen:
        client.force_login(supplier)
        client.get(reverse("accounts:profile"))
        frozen.move_to(start + timedelta(hours=2))
        assert client.get(reverse("accounts:profile")).status_code == 200


def test_session_key_rotated_on_login(raw_client):
    user = _verified_email(SupplierFactory())
    raw_client.get(reverse(LOGIN))
    session = raw_client.session
    session["probe"] = 1
    session.save()
    before = raw_client.session.session_key
    raw_client.post(reverse(LOGIN), {"login": user.email, "password": PASSWORD})
    assert raw_client.session.session_key != before
    assert raw_client.session.get("_auth_user_id") == str(user.pk)


def test_cookie_flags(settings):
    assert settings.SESSION_COOKIE_HTTPONLY and settings.SESSION_COOKIE_SAMESITE == "Lax"
    assert settings.CSRF_COOKIE_HTTPONLY and settings.X_FRAME_OPTIONS == "DENY"


# --- Журнал действий ----------------------------------------------------------------------------


def test_login_and_logout_logged_with_ip(raw_client):
    user = _verified_email(SupplierFactory())
    raw_client.post(reverse(LOGIN), {"login": user.email, "password": PASSWORD}, REMOTE_ADDR="93.170.5.6")
    raw_client.post(reverse("account_logout"), REMOTE_ADDR="93.170.5.6")
    entries = AuditLog.objects.filter(actor=user).order_by("pk")
    assert [e.action for e in entries] == [AuditAction.LOGIN, AuditAction.LOGOUT]
    assert all(e.ip == "93.170.5.6" for e in entries)


def test_audit_log_is_append_only(client, superuser):
    entry = AuditLog.objects.create(action=AuditAction.LOGIN, actor_email="x@example.com")
    entry.action = AuditAction.LOGOUT
    with pytest.raises(PermissionDenied):
        entry.save()
    with pytest.raises(PermissionDenied):
        entry.delete()
    with pytest.raises(PermissionDenied):
        AuditLog.objects.all().delete()
    with pytest.raises(PermissionDenied):
        AuditLog.objects.update(action=AuditAction.LOGOUT)

    client.force_login(superuser)
    assert client.get(reverse("admin:audit_auditlog_changelist")).status_code == 200
    assert client.get(reverse("admin:audit_auditlog_delete", args=[entry.pk])).status_code == 403
    response = client.post(reverse("admin:audit_auditlog_change", args=[entry.pk]), {"action": "logout"})
    assert response.status_code == 403
    entry.refresh_from_db()
    assert entry.action == AuditAction.LOGIN


def test_manager_cannot_read_audit_log(client, manager, settings):
    client.force_login(manager)
    # по умолчанию менеджер в админку не попадает вовсе
    assert client.get(reverse("admin:audit_auditlog_changelist"), follow=True).status_code == 403
    # и даже если админку откроют сотрудникам — журнал только суперадмину
    settings.ADMIN_SUPERUSER_ONLY = False
    assert client.get(reverse("admin:audit_auditlog_changelist")).status_code == 403


def test_roles_blocking_and_settings_are_logged():
    user = SupplierFactory()
    group = Group.objects.create(name="Тестовая роль")
    user.groups.add(group)
    user.is_active = False
    user.save()
    user.is_staff = True
    user.save()
    platform = PlatformSettings.load()
    platform.default_prepayment_percent = Decimal("40")
    platform.save()

    actions = _actions(object_id=str(user.pk))
    assert AuditAction.ROLES_CHANGED in actions and AuditAction.USER_BLOCKED in actions
    assert AuditAction.SETTINGS_CHANGED in _actions(object_type="core.platformsettings")


def test_order_status_and_payment_logged():
    staff = StaffFactory()
    order = order_services.create_order(
        verified_supplier(), ListingFactory(price=Decimal("100")), quantity=Decimal("10"),
        delivery_address="Душанбе",
    )
    order_services.change_status(order, OrderStatus.CONFIRMED, staff)
    order_services.add_payment(order, "prepayment", Decimal("100"), staff)
    actions = _actions(object_type="orders.order", object_id=str(order.pk), actor=staff)
    assert AuditAction.ORDER_STATUS in actions and AuditAction.PAYMENT in actions


def test_verification_decision_logged(superuser):
    supplier = SupplierFactory()
    submit_verification(supplier.supplier_profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    reject_verification(supplier.supplier_profile, superuser, "Фото нечёткое")
    entry = AuditLog.objects.get(action=AuditAction.VERIFICATION_REJECTED)
    assert entry.actor == superuser and entry.details["reason"] == "Фото нечёткое"


def test_new_ip_login_notifies_superadmin(client, superuser, manager):
    from django.contrib.auth.signals import user_logged_in
    from django.test import RequestFactory

    AuditLog.objects.create(action=AuditAction.LOGIN, actor=manager, actor_email=manager.email, ip="10.9.9.9")
    request = RequestFactory().get("/", REMOTE_ADDR="127.0.0.1")
    user_logged_in.send(sender=manager.__class__, request=request, user=manager)  # вход с нового адреса
    assert AuditAction.NEW_IP in _actions(actor=manager)
    assert Notification.objects.filter(recipient=superuser, title="Вход сотрудника с нового IP").exists()


# --- Документы ----------------------------------------------------------------------------------


@pytest.fixture
def document(supplier):
    submit_verification(supplier.supplier_profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    return VerificationDocument.objects.get(user=supplier)


def test_document_view_is_logged(client, document, superuser):
    client.force_login(superuser)
    assert client.get(document_url(document, superuser)).status_code == 200
    entry = AuditLog.objects.get(action=AuditAction.DOCUMENT_VIEW)
    assert entry.actor == superuser and entry.object_id == str(document.pk)


def test_document_link_expires(client, document, superuser):
    start = timezone.now()
    with freeze_time(start) as frozen:
        url = document_url(document, superuser)
        client.force_login(superuser)
        frozen.move_to(start + timedelta(minutes=6))
        assert client.get(url).status_code == 404


def test_document_link_works_only_for_its_owner_and_is_not_guessable(client, document, superuser):
    other_admin = StaffFactory(is_superuser=True)
    url = document_url(document, superuser)
    client.force_login(other_admin)
    assert client.get(url).status_code == 404  # чужая ссылка
    assert client.get(f"/private-docs/{document.pk}/").status_code == 404  # прямой id не работает
    assert client.get(url[:-3] + "xx/").status_code == 404  # подделанная подпись


# --- CSP и заголовки ------------------------------------------------------------------------------


def test_csp_header_with_nonce_on_site(client):
    response = client.get(reverse("core:home"))
    csp = response["Content-Security-Policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    html = response.content.decode()
    assert f'<script nonce="{nonce}">' in html  # inline-скрипт темы разрешён только по nonce
    assert "onsubmit=" not in html and response["X-Frame-Options"] == "DENY"


def test_admin_gets_relaxed_csp(client, superuser):
    client.force_login(superuser)
    csp = client.get(reverse("admin:index"))["Content-Security-Policy"]
    assert "'unsafe-eval'" in csp and "frame-ancestors 'none'" in csp


# --- Лимиты запросов ----------------------------------------------------------------------------


def test_rate_limit_returns_429(client, supplier, settings):
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "theme": "2/m"}
    client.force_login(supplier)
    url = reverse("accounts:set_theme")
    assert client.post(url, {"theme": "dark"}).status_code == 204
    assert client.post(url, {"theme": "light"}).status_code == 204
    response = client.post(url, {"theme": "dark"})
    assert response.status_code == 429 and "Слишком много запросов" in response.content.decode()


# --- Доступ по IP --------------------------------------------------------------------------------


def test_panel_and_admin_only_from_allowed_ips(client, superuser, settings):
    settings.PANEL_ALLOWED_IPS = ["10.0.0.0/8"]
    client.force_login(superuser)
    assert client.get(reverse("admin:index"), REMOTE_ADDR="93.170.5.6").status_code == 404
    assert client.get(reverse("admin:index"), REMOTE_ADDR="10.1.2.3").status_code == 200
    # сайт для клиентов от списка не зависит
    assert client.get(reverse("core:home"), REMOTE_ADDR="93.170.5.6").status_code == 200


def test_forwarded_for_trusted_only_behind_proxy(client, superuser, settings):
    settings.PANEL_ALLOWED_IPS = ["10.0.0.0/8"]
    client.force_login(superuser)
    spoofed = {"REMOTE_ADDR": "93.170.5.6", "HTTP_X_FORWARDED_FOR": "10.1.2.3"}
    assert client.get(reverse("admin:index"), **spoofed).status_code == 404  # заголовку не верим
    settings.TRUSTED_PROXY_COUNT = 1
    assert client.get(reverse("admin:index"), **spoofed).status_code == 200


# --- Проверки для продакшена -----------------------------------------------------------------------


def test_deploy_check_warns_about_default_admin_url(settings):
    settings.ADMIN_URL = "admin/"
    ids = {m.id for m in run_checks(include_deployment_checks=True)}
    assert "core.W001" in ids
    settings.ADMIN_URL = "team-7f3k9q/"
    ids = {m.id for m in run_checks(include_deployment_checks=True)}
    assert "core.W001" not in ids
