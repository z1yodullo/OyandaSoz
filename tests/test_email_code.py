"""
Подтверждение email КОДОМ: после регистрации — страница «Введите код», письмо с 6-значным кодом уходит
на адрес из формы регистрации; верный код подтверждает email и входит, неверный — нет.
"""

import re

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.urls import reverse

from apps.accounts.models import Role
from apps.notifications.emails import LOGO_CID

pytestmark = pytest.mark.django_db

SIGNUP = {
    "role": Role.SUPPLIER,
    "first_name": "Тест",
    "last_name": "Код",
    "email": "new.user@example.com",
    "contact_phone": "+992 90 123 45 67",
    "password1": "Str0ng-pass-123",
    "password2": "Str0ng-pass-123",
}


def _code_from(message) -> str:
    match = re.search(r"\b(\d{6})\b", message.body)
    assert match, message.body
    return match.group(1)


def _signup(client):
    response = client.post(reverse("account_signup"), SIGNUP)
    assert response.status_code == 302 and response["Location"] == reverse("account_email_verification_sent")
    return mail.outbox[-1]


def test_code_sent_to_registering_user(raw_client):
    message = _signup(raw_client)
    assert message.to == ["new.user@example.com"]
    code = _code_from(message)
    assert code in message.subject and "example.com/accounts/confirm" not in message.body  # код, а не ссылка
    html = next(c for c, mime in message.alternatives if mime == "text/html")
    assert code in html and f"cid:{LOGO_CID}" in html

    page = raw_client.get(reverse("account_email_verification_sent")).content.decode()
    assert "Введите код из письма" in page and "new.user@example.com" in page and 'autocomplete="one-time-code"' in page


def test_correct_code_confirms_and_logs_in(raw_client):
    code = _code_from(_signup(raw_client))
    response = raw_client.post(reverse("account_email_verification_sent"), {"code": code})
    assert response.status_code == 302
    assert EmailAddress.objects.get(email="new.user@example.com").verified
    assert "_auth_user_id" in raw_client.session


def test_wrong_code_rejected(raw_client):
    _signup(raw_client)
    response = raw_client.post(reverse("account_email_verification_sent"), {"code": "000000"})
    assert response.status_code == 200
    assert not EmailAddress.objects.get(email="new.user@example.com").verified
    assert "_auth_user_id" not in raw_client.session


def test_resend_new_code(raw_client):
    from django.core.cache import cache

    first = _code_from(_signup(raw_client))
    # сразу повторно нельзя (лимит allauth: 1 письмо в 10 с) — имитируем, что время прошло
    raw_client.post(reverse("account_email_verification_sent"), {"action": "resend"})
    assert len(mail.outbox) == 1
    cache.clear()
    raw_client.post(reverse("account_email_verification_sent"), {"action": "resend"})
    assert len(mail.outbox) == 2 and mail.outbox[-1].to == ["new.user@example.com"]
    assert len(_code_from(mail.outbox[-1])) == 6 and first.isdigit()


def test_change_email_on_typo(raw_client):
    _signup(raw_client)
    page = raw_client.get(reverse("account_email_verification_sent")).content.decode()
    assert "Указать другой email" in page and "Отправить новый код" in page
    raw_client.post(reverse("account_email_verification_sent"), {"action": "change", "email": "fixed@example.com"})
    assert mail.outbox[-1].to == ["fixed@example.com"]
    code = _code_from(mail.outbox[-1])
    raw_client.post(reverse("account_email_verification_sent"), {"code": code})
    assert EmailAddress.objects.get(email="fixed@example.com").verified


def test_stale_login_stage_does_not_loop(raw_client):
    """
    Сессия с незавершённой стадией «подтвердите email» без данных о коде (вход начат, когда
    подтверждение было ссылкой) раньше давала вечный цикл /accounts/login/ ↔ /accounts/confirm-email/.
    """
    from allauth.account.internal.flows.email_verification_by_code import EMAIL_VERIFICATION_CODE_SESSION_KEY

    raw_client.post(reverse("account_signup"), {**SIGNUP, "email": "stale@example.com"})
    session = raw_client.session
    assert session.get("account_login")  # стадия входа «подтвердите email»
    session.pop(EMAIL_VERIFICATION_CODE_SESSION_KEY, None)  # а данных о коде нет (как у старой сессии)
    session.save()

    response = raw_client.get(reverse("account_login"), follow=True)  # при цикле — RedirectCycleError
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == reverse("account_login")
    assert "Сессия входа устарела" in response.content.decode()

    # дальше обычный вход по паролю → свежий код на почту
    # (письмо с кодом — не чаще 1 раза в 10 с; имитируем, что после регистрации прошло время)
    from django.core.cache import cache

    cache.clear()
    mail.outbox.clear()
    response = raw_client.post(reverse("account_login"), {"login": "stale@example.com", "password": SIGNUP["password1"]})
    assert response["Location"] == reverse("account_email_verification_sent")
    assert mail.outbox and mail.outbox[-1].to == ["stale@example.com"]
    code = _code_from(mail.outbox[-1])
    raw_client.post(reverse("account_email_verification_sent"), {"code": code})
    assert EmailAddress.objects.get(email="stale@example.com").verified and "_auth_user_id" in raw_client.session


def test_login_right_after_signup_explains_code_already_sent(raw_client):
    """
    Человек нажал «Отмена» на странице кода и сразу входит снова (или входит с другого устройства):
    новый код ещё нельзя слать — понятное сообщение, а не «слишком много попыток».
    """
    _signup(raw_client)
    raw_client.post(reverse("account_logout"))  # «Отмена» на странице ввода кода
    response = raw_client.post(reverse("account_login"), {"login": SIGNUP["email"], "password": SIGNUP["password1"]})
    html = response.content.decode()
    assert response.status_code == 200
    assert "Код подтверждения уже отправлен" in html and "Слишком много" not in html


def test_real_bruteforce_message_unchanged(raw_client):
    """Подбор пароля к подтверждённому аккаунту — прежнее сообщение allauth (блокировка axes — отдельно)."""
    from .factories import PASSWORD, SupplierFactory

    user = SupplierFactory()
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    for _ in range(5):
        raw_client.post(reverse("account_login"), {"login": user.email, "password": "wrong-pass"})
    html = raw_client.post(reverse("account_login"), {"login": user.email, "password": "wrong-pass"}).content.decode()
    assert "Код подтверждения уже отправлен" not in html
    assert PASSWORD  # пароль фабрики не использовался
