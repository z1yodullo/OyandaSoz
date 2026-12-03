"""Письма: полные ссылки на сайт и команда проверки почты."""

import pytest
from django.core import mail
from django.core.management import call_command

from apps.notifications.models import NotificationKind
from apps.notifications.services import absolute_url, notify

pytestmark = pytest.mark.django_db


def test_absolute_url(settings):
    settings.SITE_URL = "https://oyandasoz.tj"
    assert absolute_url("/orders/5/") == "https://oyandasoz.tj/orders/5/"
    assert absolute_url("https://x.tj/a") == "https://x.tj/a"
    assert absolute_url("") == ""


def test_email_contains_full_link(supplier, settings, django_capture_on_commit_callbacks):
    settings.SITE_URL = "https://oyandasoz.tj"
    with django_capture_on_commit_callbacks(execute=True):
        notify(supplier, NotificationKind.ORDER, "Заказ", "Текст", url="/orders/1/", email=True)
    assert "https://oyandasoz.tj/orders/1/" in mail.outbox[0].body


def test_send_test_email_command():
    call_command("send_test_email", "test@example.com")
    assert mail.outbox[0].to == ["test@example.com"]
