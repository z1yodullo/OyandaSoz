"""Основные страницы открываются без ошибок шаблонов (для разных ролей)."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("name", ["core:home", "account_login", "account_signup", "account_reset_password"])
def test_public_pages(client, name):
    assert client.get(reverse(name)).status_code == 200


def test_google_button_shown_when_configured(client, settings):
    settings.GOOGLE_CLIENT_ID = "x"
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {"APPS": [{"client_id": "x", "secret": "y", "key": ""}], "SCOPE": ["email"]}
    }
    assert "Google" in client.get(reverse("account_login")).content.decode()


@pytest.mark.parametrize("role", ["supplier", "dealer"])
@pytest.mark.parametrize("name", ["accounts:profile", "accounts:verification", "notifications:list"])
def test_private_pages_for_roles(client, request, role, name):
    client.force_login(request.getfixturevalue(role))
    assert client.get(reverse(name)).status_code == 200


def test_admin_dealer_page(client, superuser, dealer):
    client.force_login(superuser)
    url = reverse("admin:accounts_dealerprofile_change", args=[dealer.dealer_profile.pk])
    assert client.get(url).status_code == 200
    assert client.get(reverse("admin:index")).status_code == 200
