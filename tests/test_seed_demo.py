"""Демо-данные: демо-аккаунты входят по паролю без письма с подтверждением (адреса @example.com)."""

import pytest
from allauth.account.models import EmailAddress
from django.core.management import call_command
from django.urls import reverse

from apps.listings.management.commands.seed_demo_listings import DEALERS, DEMO_PASSWORD, SUPPLIER_EMAIL

from .factories import ProductFactory

pytestmark = pytest.mark.django_db


def test_demo_accounts_have_verified_email_and_can_log_in(client, settings):
    settings.DEBUG = True
    ProductFactory()
    call_command("seed_demo_listings")
    call_command("seed_demo_listings")  # повторный запуск не ломается и не дублирует адреса

    emails = [d[0] for d in DEALERS] + [SUPPLIER_EMAIL]
    for email in emails:
        assert EmailAddress.objects.filter(email=email, verified=True, primary=True).count() == 1

    response = client.post(reverse("account_login"), {"login": DEALERS[0][0], "password": DEMO_PASSWORD})
    assert response.status_code == 302
    assert "confirm-email" not in response["Location"]
    assert client.session.get("_auth_user_id")


def test_seed_demo_team(settings, db):
    from django.core.management import call_command

    from apps.accounts.models import User, VerificationStatus

    settings.DEBUG = True
    call_command("seed_demo_team", stdout=None)
    call_command("seed_demo_team", stdout=None)  # повторный запуск ничего не ломает
    manager = User.objects.get(email="demo-manager@example.com")
    moderator = User.objects.get(email="demo-moderator@example.com")
    assert manager.is_staff and manager.has_perm("panel.section_orders")
    assert not manager.has_perm("panel.section_verification")
    assert moderator.has_perm("panel.section_verification")
    dealer = User.objects.get(email="demo-dealer-new@example.com")
    assert dealer.is_dealer and dealer.profile.verification_status == VerificationStatus.NOT_SUBMITTED
    dealer.profile.verification_status = VerificationStatus.APPROVED
    dealer.profile.save()
    call_command("seed_demo_team", "--reset", stdout=None)
    dealer.profile.refresh_from_db()
    assert dealer.profile.verification_status == VerificationStatus.NOT_SUBMITTED
