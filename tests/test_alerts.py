"""
Оповещения о сбоях: ошибка на сайте и упавшая фоновая задача → суперадминам (сайт + письмо), без дублей;
«молчание» Celery → плашка на главной панели у суперадмина.
"""

import logging

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse
from freezegun import freeze_time

from apps.core import alerts
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _alerts_on(settings):
    settings.ERROR_ALERTS_ENABLED = True
    settings.ERROR_ALERT_EMAILS = ["ops@example.com"]


def _log_error(path="/orders/5/"):
    request = RequestFactory().get(path)
    try:
        raise ValueError("сломалось")
    except ValueError:
        logging.getLogger("django.request").error("Internal Server Error: %s", path, exc_info=True,
                                                  extra={"request": request, "status_code": 500})


def test_site_error_notifies_superadmins_once(superuser, manager):
    _log_error()
    _log_error()  # тот же сбой ещё раз — без дубля
    notes = Notification.objects.filter(recipient=superuser, title__startswith="Ошибка на сайте")
    assert notes.count() == 1 and "ValueError" in notes.get().text and "/orders/5/" in notes.get().text
    assert not Notification.objects.filter(recipient=manager).exists()  # только суперадминам
    assert len(mail.outbox) == 1
    assert set(mail.outbox[0].to) == {superuser.email, "ops@example.com"}

    _log_error("/catalog/")  # другой сбой — отдельное оповещение
    assert Notification.objects.filter(recipient=superuser).count() == 2


def test_task_failure_alert_mentions_email_settings(superuser):
    class FakeTask:
        name = "apps.notifications.tasks.send_email_task"

    alerts.on_task_failure(sender=FakeTask(), exception=OSError("SMTP недоступен"), einfo=None)
    note = Notification.objects.get(recipient=superuser)
    assert "send_email_task" in note.title and "DOCKER_EMAIL_URL" in note.text


def test_alerts_can_be_disabled(superuser, settings):
    settings.ERROR_ALERTS_ENABLED = False
    _log_error()
    assert not Notification.objects.exists() and not mail.outbox


def test_broken_alert_does_not_break_request(superuser, monkeypatch):
    monkeypatch.setattr(alerts, "_send_mail", lambda *a: (_ for _ in ()).throw(RuntimeError("smtp")))
    _log_error()  # исключение внутри оповещения не выходит наружу


def test_celery_silence_banner_for_superadmin(client, superuser, manager):
    cache.clear()
    with freeze_time() as frozen:
        client.force_login(superuser)
        assert "Фоновые задачи не отвечают" not in client.get(reverse("panel:dashboard")).content.decode()  # рано судить
        frozen.tick(16 * 60)
        html = client.get(reverse("panel:dashboard")).content.decode()
        assert "Фоновые задачи не отвечают" in html and "celery_worker" in html

        alerts.record_heartbeat()  # Celery ожил
        assert "Фоновые задачи не отвечают" not in client.get(reverse("panel:dashboard")).content.decode()

        frozen.tick(16 * 60)
        client.force_login(manager)  # менеджеру плашку не показываем
        assert "Фоновые задачи не отвечают" not in client.get(reverse("panel:dashboard")).content.decode()


def test_heartbeat_task_and_periodic_task_seeded():
    from django.core.management import call_command
    from django_celery_beat.models import PeriodicTask

    from apps.core.tasks import heartbeat

    cache.clear()
    heartbeat.delay()
    assert cache.get(alerts.HEARTBEAT_KEY)
    call_command("seed_initial_data", stdout=None)
    assert PeriodicTask.objects.filter(task="apps.core.tasks.heartbeat", enabled=True).exists()
