"""
Этап 6 панели: журнал действий (только суперадмин, только чтение), настройки (наценки, % предоплаты),
сотрудники (добавить, роль, сброс 2FA, блокировка), Django admin — только суперадмину.
"""

from decimal import Decimal

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.urls import reverse

from apps.accounts.roles import MANAGER_GROUP, MODERATOR_GROUP
from apps.audit.models import AuditAction, AuditLog
from apps.core.models import PlatformSettings

from .conftest import enable_totp
from .factories import CategoryFactory, StaffFactory

pytestmark = pytest.mark.django_db

STRONG = "Kx9#mPq2wLz7!"


# --- Доступ ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["panel:audit", "panel:settings", "panel:staff", "panel:staff_new"])
def test_only_superuser(client, manager, moderator, superuser, name):
    for user, code in ((manager, 403), (moderator, 403), (superuser, 200)):
        client.force_login(user)
        assert client.get(reverse(name)).status_code == code


def test_django_admin_only_for_superuser_by_default(client, manager, superuser, settings):
    assert settings.ADMIN_SUPERUSER_ONLY is True
    client.force_login(manager)
    assert client.get(reverse("admin:index"), follow=True).status_code == 403
    client.force_login(superuser)
    assert client.get(reverse("admin:index")).status_code == 200


# --- Журнал ---------------------------------------------------------------------------------------


def test_audit_list_filters(client, superuser, manager):
    AuditLog.objects.create(action=AuditAction.PAYMENT, actor=manager, actor_email=manager.email, object_repr="№000007")
    AuditLog.objects.create(action=AuditAction.LOGIN, actor_email="other@example.com", ip="10.1.1.1")
    client.force_login(superuser)
    html = client.get(reverse("panel:audit"), {"action": "payment"}).content.decode()
    assert "№000007" in html and "other@example.com" not in html
    html = client.get(reverse("panel:audit"), {"q": "10.1.1.1"}).content.decode()
    assert "other@example.com" in html and "№000007" not in html
    page = client.get(reverse("panel:audit"), {"user": manager.pk}).context["page"]
    assert all(e.actor_id == manager.pk or e.object_id == str(manager.pk) for e in page)


def test_audit_has_no_write_endpoints(client, superuser):
    entry = AuditLog.objects.create(action=AuditAction.LOGIN, actor_email="x@example.com")
    client.force_login(superuser)
    assert client.post(reverse("panel:audit"), {"id": entry.pk}).status_code in (200, 405)
    assert AuditLog.objects.filter(pk=entry.pk, action=AuditAction.LOGIN).exists()


# --- Настройки ------------------------------------------------------------------------------------


def test_platform_settings_saved_and_logged(client, superuser, manager):
    client.force_login(manager)
    assert client.post(reverse("panel:settings_platform"), {"default_markup_percent": "50"}).status_code == 403
    client.force_login(superuser)
    client.post(reverse("panel:settings_platform"),
                {"default_markup_percent": "12.5", "default_prepayment_percent": "40"})
    s = PlatformSettings.load()
    assert s.default_markup_percent == Decimal("12.5") and s.default_prepayment_percent == Decimal("40")
    assert AuditLog.objects.filter(action=AuditAction.SETTINGS_CHANGED, actor=superuser).exists()


def test_category_markups(client, superuser):
    a = CategoryFactory(markup_percent=Decimal("10"))
    b = CategoryFactory()
    client.force_login(superuser)
    client.post(reverse("panel:settings_markups"), {f"markup_{a.pk}": "", f"markup_{b.pk}": "15,5"})
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.markup_percent is None and b.markup_percent == Decimal("15.50")
    assert AuditLog.objects.filter(action=AuditAction.SETTINGS_CHANGED, object_id=str(b.pk)).exists()

    client.post(reverse("panel:settings_markups"), {f"markup_{b.pk}": "900"})  # больше 500 — нельзя
    b.refresh_from_db()
    assert b.markup_percent == Decimal("15.50")


# --- Сотрудники -----------------------------------------------------------------------------------


def test_create_staff_with_strong_password(client, superuser):
    from apps.accounts.models import User

    client.force_login(superuser)
    url = reverse("panel:staff_new")
    data = {"email": "New.Manager@Example.com", "first_name": "Новый", "role": "manager",
            "password1": "short-pass1", "password2": "short-pass1"}
    response = client.post(url, data)
    assert response.status_code == 200 and not User.objects.filter(email__iexact="new.manager@example.com").exists()

    client.post(url, {**data, "password1": STRONG, "password2": STRONG})
    user = User.objects.get(email="new.manager@example.com")
    assert user.is_staff and not user.is_superuser
    assert list(user.groups.values_list("name", flat=True)) == [MANAGER_GROUP]
    assert user.check_password(STRONG)
    assert EmailAddress.objects.filter(user=user, verified=True).exists()
    assert AuditLog.objects.filter(action=AuditAction.ROLES_CHANGED, object_id=str(user.pk), actor=superuser).exists()


def test_change_role_rules(client, superuser, manager):
    client.force_login(superuser)
    client.post(reverse("panel:staff_role", args=[manager.pk]), {"role": "moderator"})
    manager.refresh_from_db()
    assert list(manager.groups.values_list("name", flat=True)) == [MODERATOR_GROUP]

    # себе роль не меняют; последнего суперадмина не понижают
    client.post(reverse("panel:staff_role", args=[superuser.pk]), {"role": "manager"})
    superuser.refresh_from_db()
    assert superuser.is_superuser

    other_admin = StaffFactory(is_superuser=True)
    client.force_login(other_admin)
    client.post(reverse("panel:staff_role", args=[superuser.pk]), {"role": "manager"})
    superuser.refresh_from_db()
    assert not superuser.is_superuser  # другой суперадмин остался — можно


def test_last_superadmin_protected():
    from apps.accounts import staff

    admin = StaffFactory(is_superuser=True)
    other = StaffFactory(is_superuser=True)
    staff.set_role(admin, other, staff.ROLE_MANAGER)
    with pytest.raises(staff.StaffError):
        staff.set_role(StaffFactory(is_superuser=True, is_active=False), admin, staff.ROLE_MANAGER)


def test_reset_mfa(client, superuser, manager):
    enable_totp(manager)
    client.force_login(superuser)
    client.post(reverse("panel:staff_reset_mfa", args=[manager.pk]))
    assert not Authenticator.objects.filter(user=manager).exists()
    assert AuditLog.objects.filter(action=AuditAction.MFA_ADMIN_RESET, object_id=str(manager.pk), actor=superuser).exists()
    # свою 2FA сбросить нельзя
    client.post(reverse("panel:staff_reset_mfa", args=[superuser.pk]))
    assert Authenticator.objects.filter(user=superuser).exists()


def test_block_staff_with_reason(client, superuser, manager):
    client.force_login(superuser)
    client.post(reverse("panel:staff_block", args=[manager.pk]), {"reason": "Уволен"})
    manager.refresh_from_db()
    assert not manager.is_active and manager.blocked_reason == "Уволен"
    html = client.get(reverse("panel:staff")).content.decode()
    assert "заблокирован" in html
    client.post(reverse("panel:staff_block", args=[manager.pk]))
    manager.refresh_from_db()
    assert manager.is_active


def test_staff_list_shows_roles_and_mfa(client, superuser, manager, moderator):
    enable_totp(manager)
    client.force_login(superuser)
    rows = {r["user"].pk: r for r in client.get(reverse("panel:staff")).context["rows"]}
    assert rows[manager.pk]["role"] == "Менеджер" and rows[manager.pk]["mfa"]
    assert rows[moderator.pk]["role"] == "Модератор" and not rows[moderator.pk]["mfa"]
    assert rows[superuser.pk]["role"] == "Суперадмин"


def test_reset_staff_mfa_command_still_works(manager):
    from django.core.management import call_command

    enable_totp(manager)
    call_command("reset_staff_mfa", manager.email, stdout=None)
    assert not Authenticator.objects.filter(user=manager).exists()
