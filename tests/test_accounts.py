"""Регистрация, роли, выбор роли после Google, профиль."""

import pytest
from django.core import mail
from django.urls import reverse

from apps.accounts.models import DealerProfile, Role, SupplierProfile, User

from .factories import StaffFactory, UserFactory

pytestmark = pytest.mark.django_db


def test_email_signup_creates_user_with_role_and_sends_confirmation(client):
    response = client.post(
        reverse("account_signup"),
        {
            "role": Role.DEALER,
            "first_name": "Фарход",
            "last_name": "Каримов",
            "email": "Dealer@Example.com",
            "contact_phone": "+992 90 123 45 67",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        },
    )
    assert response.status_code == 302

    user = User.objects.get(email__iexact="dealer@example.com")
    assert user.role == Role.DEALER
    assert user.phone == "+992 90 123 45 67"
    # профиль под роль создаётся автоматически
    assert DealerProfile.objects.filter(user=user).exists()
    assert not SupplierProfile.objects.filter(user=user).exists()
    # письмо подтверждения ушло через Celery (в тестах — сразу)
    assert len(mail.outbox) == 1
    assert "dealer@example.com" in mail.outbox[0].to[0].lower()


def test_signup_requires_role(client):
    response = client.post(
        reverse("account_signup"),
        {
            "first_name": "Без роли",
            "email": "norole@example.com",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        },
    )
    assert response.status_code == 200
    assert not User.objects.filter(email="norole@example.com").exists()


def test_user_without_role_is_sent_to_onboarding(client):
    """Так выглядит пользователь после первого входа через Google."""
    user = UserFactory(role="")
    client.force_login(user)

    response = client.get(reverse("accounts:profile"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("accounts:onboarding_role"))

    response = client.post(reverse("accounts:onboarding_role"), {"role": Role.SUPPLIER})
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.role == Role.SUPPLIER
    assert SupplierProfile.objects.filter(user=user).exists()

    assert client.get(reverse("accounts:profile")).status_code == 200


def test_onboarding_ignores_external_next(client):
    user = UserFactory(role="")
    client.force_login(user)
    response = client.post(
        reverse("accounts:onboarding_role"), {"role": Role.SUPPLIER, "next": "https://evil.example/"}
    )
    assert response["Location"] == reverse("accounts:profile")


def test_staff_without_role_is_not_redirected(client):
    client.force_login(StaffFactory(role=""))
    assert client.get(reverse("accounts:profile")).status_code == 200


def test_profile_update_phone(client, supplier):
    client.force_login(supplier)
    response = client.post(
        reverse("accounts:profile"),
        {"first_name": "Али", "last_name": "Саидов", "phone": "+992 93 000 00 00"},
    )
    assert response.status_code == 302
    supplier.refresh_from_db()
    assert supplier.phone == "+992 93 000 00 00"


def test_profile_rejects_bad_phone(client, supplier):
    client.force_login(supplier)
    response = client.post(reverse("accounts:profile"), {"first_name": "Али", "phone": "позвоните мне"})
    assert response.status_code == 200
    assert "phone" in response.context["form"].errors
