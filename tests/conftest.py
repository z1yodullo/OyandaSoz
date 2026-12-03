import time

import pytest
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.internal.userkit import user_id_to_str
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client

from apps.accounts.roles import MANAGER_GROUP, MODERATOR_GROUP

from .factories import DealerFactory, StaffFactory, SupplierFactory


@pytest.fixture(autouse=True)
def _media_tmp(settings, tmp_path):
    """Каждый тест пишет файлы в свои временные папки."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private_media"


@pytest.fixture(autouse=True)
def _clear_cache():
    """Лимиты запросов (allauth, django-ratelimit) и блокировки живут в кэше — каждый тест с чистого листа."""
    cache.clear()
    yield
    cache.clear()


def enable_totp(user) -> str:
    """Подключает сотруднику 2FA (как будто он отсканировал QR-код). Возвращает секрет."""
    secret = generate_totp_secret()
    if not Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists():
        TOTP.activate(user, secret)
    return secret


class StaffAwareClient(Client):
    """
    Тестовый клиент: `force_login` сотрудника = вход с подтверждением 2FA.
    В бою сотрудник без 2FA дальше страниц /accounts/ не пройдёт (StaffSecurityMiddleware);
    тесты, проверяющие саму 2FA, используют `raw_client` — без этой подстановки.
    """

    def force_login(self, user, backend=None):
        super().force_login(user, backend)
        if user.is_staff:
            enable_totp(user)
            session = self.session
            session[AUTHENTICATION_METHODS_SESSION_KEY] = [{"method": "mfa", "at": time.time(), "type": "totp"}]
            session["account_authentication_methods_user"] = user_id_to_str(user)
            session.save()


@pytest.fixture
def client():
    return StaffAwareClient()


@pytest.fixture
def raw_client():
    """Обычный клиент Django — без автоматической 2FA для сотрудников."""
    return Client()


@pytest.fixture
def supplier(db):
    return SupplierFactory()


@pytest.fixture
def dealer(db):
    return DealerFactory()


@pytest.fixture
def superuser(db):
    return StaffFactory(is_superuser=True)


@pytest.fixture
def manager(db):
    """Сотрудник из группы «Менеджер» (права как в бою, через setup_roles)."""
    call_command("setup_roles", stdout=None)
    user = StaffFactory()
    user.groups.add(Group.objects.get(name=MANAGER_GROUP))
    return user


@pytest.fixture
def moderator(db):
    """Сотрудник из группы «Модератор»: верификация, справочник, блокировка."""
    call_command("setup_roles", stdout=None)
    user = StaffFactory()
    user.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return user
