"""Почта в два места: основной сервер (Gmail) + копия в Mailpit."""

import pytest
from django.core import mail
from django.core.mail import EmailMessage

from apps.core import mail as mirror_mail

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


class FailingBackend:
    """Основной сервер, который отказал (как Gmail с неверным паролем приложения)."""

    def __init__(self, fail_silently=False, **kwargs):
        self.fail_silently = fail_silently

    def send_messages(self, messages):
        if self.fail_silently:
            return 0
        raise OSError("535 BadCredentials")


@pytest.fixture
def mirror_settings(settings):
    settings.EMAIL_BACKEND = "apps.core.mail.MirrorEmailBackend"
    settings.EMAIL_PRIMARY_BACKEND = LOCMEM
    settings.EMAIL_MIRROR_CONFIG = {"EMAIL_BACKEND": LOCMEM, "EMAIL_HOST": "mailpit", "EMAIL_PORT": 1025}
    return settings


def _send(subject="Код подтверждения", body="Ваш код: 123456"):
    return EmailMessage(subject, body, "noreply@oyandasoz.tj", ["client@example.com"]).send()


def test_letter_goes_to_primary_and_copy_to_mailpit(mirror_settings):
    assert _send() == 1
    # locmem складывает оба письма в один ящик: копия (Mailpit) + основное (Gmail)
    assert len(mail.outbox) == 2
    assert all(m.to == ["client@example.com"] for m in mail.outbox)


def test_primary_failure_still_leaves_copy_in_mailpit(mirror_settings):
    mirror_settings.EMAIL_PRIMARY_BACKEND = "tests.test_mail_mirror.FailingBackend"
    with pytest.raises(OSError):  # ошибка не глотается: Celery повторит, суперадмин получит оповещение
        _send()
    assert len(mail.outbox) == 1
    assert "123456" in mail.outbox[0].body


def test_retry_does_not_duplicate_copy(mirror_settings):
    mirror_settings.EMAIL_PRIMARY_BACKEND = "tests.test_mail_mirror.FailingBackend"
    for _ in range(3):  # Celery повторяет то же письмо
        with pytest.raises(OSError):
            _send()
    assert len(mail.outbox) == 1


def test_mailpit_failure_does_not_block_primary(mirror_settings, monkeypatch):
    def broken(*args, **kwargs):
        raise ConnectionRefusedError("mailpit не запущен")

    monkeypatch.setattr(mirror_mail, "_connection", broken)
    assert _send() == 1
    assert len(mail.outbox) == 1  # только основное

    monkeypatch.undo()  # Mailpit снова доступен — повтор того же письма даёт копию
    _send()
    assert len(mail.outbox) == 3


def test_connection_options_from_url():
    import environ

    config = environ.Env.email_url_config("smtp+tls://user%40gmail.com:secret@smtp.gmail.com:587")
    conn = mirror_mail._connection(config, fail_silently=True)
    assert (conn.host, conn.port, conn.username, conn.password) == ("smtp.gmail.com", 587, "user@gmail.com", "secret")
    assert conn.use_tls is True


def test_mailpit_connection_does_not_inherit_gmail_settings(settings):
    """Без TLS и логина, даже если основной сервер — Gmail с TLS."""
    import environ

    settings.EMAIL_USE_TLS = True
    settings.EMAIL_HOST_USER = "user@gmail.com"
    settings.EMAIL_HOST_PASSWORD = "secret"
    conn = mirror_mail._connection(environ.Env.email_url_config("smtp://mailpit:1025"), fail_silently=True)
    assert (conn.host, conn.port, conn.use_tls, conn.use_ssl) == ("mailpit", 1025, False, False)
    assert not conn.username and not conn.password
