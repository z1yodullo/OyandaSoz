"""
Дополнение к верификации: паспорт + селфи, чек-листы админа, выезд на склад,
автоматическое снятие верификации по сроку паспорта, сервис онлайн-проверки.
"""

from datetime import date

import pytest
from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils.datastructures import MultiValueDict
from django_celery_beat.models import PeriodicTask
from freezegun import freeze_time

from apps.accounts import services, tasks
from apps.accounts.forms import SupplierVerificationForm
from apps.accounts.models import VerificationDocument, VerificationStatus
from apps.accounts.verification import (
    DEALER_CHECKLIST,
    SUPPLIER_CHECKLIST,
    WAREHOUSE_VISIT_CHECKLIST,
    AutoCheckStatus,
    CheckResult,
    ManualVerificationProvider,
    VerificationProvider,
)
from apps.notifications.models import Notification

from .factories import image_file, make_verified, pdf_file

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _admin_open_to_staff(settings):
    """
    Здесь проверяются права ВНУТРИ Django admin для сотрудников — вторая линия защиты на случай
    ADMIN_SUPERUSER_ONLY=False (по умолчанию в админку пускается только суперадмин).
    """
    settings.ADMIN_SUPERUSER_ONLY = False


def _form(user, files=None, **data):
    base = {
        "work_type": "private",
        "phone": "+992 90 111 22 33",
        "passport_full_name": "Тестов  Тест Тестович",
        "passport_number": "a 123-4567",
        "passport_expires_at": "2030-05-01",
    }
    base.update(data)
    if files is None:
        files = {"passport_files": [image_file()], "selfie_files": [image_file("s.jpg")]}
    return SupplierVerificationForm(base, MultiValueDict(files), instance=user.supplier_profile, user=user)


def _tick(obj, checklist):
    for name, _label in checklist:
        setattr(obj, name, True)
    obj.save()


def _pending_supplier(user, expires=date(2030, 1, 1)):
    profile = user.supplier_profile
    profile.passport_expires_at = expires
    profile.save()
    services.submit_verification(profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    return profile


# --- Форма снабженца ---------------------------------------------------------------------


@freeze_time("2026-12-01")
def test_supplier_form_normalizes_passport_data(supplier):
    form = _form(supplier)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["passport_number"] == "A1234567"
    assert form.cleaned_data["passport_full_name"] == "Тестов Тест Тестович"
    types = {t for t, _f in form.documents()}
    assert types == {VerificationDocument.DocType.PASSPORT, VerificationDocument.DocType.PASSPORT_SELFIE}


@freeze_time("2026-12-01")
def test_selfie_required_and_must_be_photo(supplier):
    form = _form(supplier, files={"passport_files": [image_file()]})
    assert not form.is_valid() and "selfie_files" in form.errors
    form = _form(supplier, files={"passport_files": [image_file()], "selfie_files": [pdf_file()]})
    assert not form.is_valid() and "selfie_files" in form.errors


@freeze_time("2026-12-01")
@pytest.mark.parametrize("field", ["passport_full_name", "passport_number", "passport_expires_at"])
def test_passport_fields_required(supplier, field):
    form = _form(supplier, **{field: ""})
    assert not form.is_valid() and field in form.errors


@freeze_time("2026-12-01")
def test_expired_passport_rejected_in_form(supplier):
    assert not _form(supplier, passport_expires_at="2026-11-30").is_valid()
    assert _form(supplier, passport_expires_at="2026-12-01").is_valid()  # последний день ещё действует


@freeze_time("2026-12-01")
def test_bad_passport_number(supplier):
    form = _form(supplier, passport_number="№12")
    assert not form.is_valid() and "passport_number" in form.errors


# --- Чек-лист админа ------------------------------------------------------------------------


def test_approve_requires_full_supplier_checklist(supplier, superuser):
    profile = _pending_supplier(supplier)
    profile.check_photo_clear = True
    profile.save()
    with pytest.raises(services.VerificationError, match="Лицо"):
        services.approve_verification(profile, superuser)
    _tick(profile, SUPPLIER_CHECKLIST)
    services.approve_verification(profile, superuser)
    assert profile.verification_status == VerificationStatus.APPROVED


def test_approve_requires_dealer_checklist(dealer, superuser):
    profile = dealer.dealer_profile
    services.submit_verification(profile, [(VerificationDocument.DocType.REGISTRATION_CERTIFICATE, pdf_file())])
    with pytest.raises(services.VerificationError):
        services.approve_verification(profile, superuser)
    _tick(profile, DEALER_CHECKLIST)
    services.approve_verification(profile, superuser)
    assert profile.is_verified


@freeze_time("2026-12-01")
def test_cannot_approve_expired_passport_even_with_checklist(supplier, superuser):
    profile = _pending_supplier(supplier, expires=date(2026, 11, 1))
    _tick(profile, SUPPLIER_CHECKLIST)
    with pytest.raises(services.VerificationError, match="паспорта"):
        services.approve_verification(profile, superuser)


def test_resubmit_resets_checklist(supplier, superuser):
    profile = _pending_supplier(supplier)
    _tick(profile, SUPPLIER_CHECKLIST)
    services.reject_verification(profile, superuser, "Нечёткое селфи")
    services.submit_verification(profile, [(VerificationDocument.DocType.PASSPORT_SELFIE, image_file())])
    profile.refresh_from_db()
    assert not any(getattr(profile, name) for name, _l in SUPPLIER_CHECKLIST)


# --- Выезд на склад и значок --------------------------------------------------------------


def test_badge_requires_visit_checklist_and_date(dealer, superuser):
    profile = make_verified(dealer).dealer_profile
    _tick(profile, WAREHOUSE_VISIT_CHECKLIST)
    with pytest.raises(services.VerificationError, match="дату"):
        services.grant_trusted_badge(profile, superuser)
    profile.visited_at = date(2026, 11, 30)
    profile.save()
    services.grant_trusted_badge(profile, superuser)
    assert profile.is_trusted


# --- Срок действия паспорта (задача раз в день) ---------------------------------------------


def _approved_supplier(factory_user, expires):
    profile = factory_user.supplier_profile
    profile.verification_status = VerificationStatus.APPROVED
    profile.passport_expires_at = expires
    profile.check_passport_valid = True
    profile.save()
    return profile


@freeze_time("2026-12-01 09:00")
def test_expired_passport_revokes_verification(django_capture_on_commit_callbacks):
    from .factories import SupplierFactory

    expired = _approved_supplier(SupplierFactory(), date(2026, 11, 30))
    last_day = _approved_supplier(SupplierFactory(), date(2026, 12, 1))
    no_date = _approved_supplier(SupplierFactory(), None)  # подтверждён до появления поля — не трогаем
    pending = SupplierFactory().supplier_profile
    pending.verification_status = VerificationStatus.PENDING
    pending.passport_expires_at = date(2020, 1, 1)
    pending.save()

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert tasks.expire_outdated_passports.delay().get() == 1

    expired.refresh_from_db()
    assert expired.verification_status == VerificationStatus.REJECTED
    assert "паспорт" in expired.rejection_reason.lower()
    assert expired.reviewed_by is None
    assert not expired.check_passport_valid
    assert expired.can_submit  # можно загрузить новый паспорт

    note = Notification.objects.get(recipient=expired.user)
    assert "просрочен" in note.title
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [expired.user.email]

    for other in (last_day, no_date):
        other.refresh_from_db()
        assert other.verification_status == VerificationStatus.APPROVED
    pending.refresh_from_db()
    assert pending.verification_status == VerificationStatus.PENDING

    # повторный запуск ничего не делает и не шлёт письма повторно
    assert services.expire_outdated_passports() == 0


@freeze_time("2026-12-01")
def test_revoked_supplier_loses_access_to_demands(supplier):
    from apps.accounts.permissions import can_create_demand

    _approved_supplier(supplier, date(2026, 11, 1))
    supplier.refresh_from_db()
    assert can_create_demand(supplier)
    services.expire_outdated_passports()
    supplier.refresh_from_db()
    assert not can_create_demand(supplier)


def test_seed_creates_daily_passport_task():
    call_command("seed_initial_data", stdout=None)
    task = PeriodicTask.objects.get(task="apps.accounts.tasks.expire_outdated_passports")
    assert task.crontab.hour == "6" and task.crontab.minute == "0"
    call_command("seed_initial_data", stdout=None)  # идемпотентно
    assert PeriodicTask.objects.filter(task="apps.accounts.tasks.expire_outdated_passports").count() == 1


# --- Сервис онлайн-проверки -----------------------------------------------------------------


class PassingProvider(VerificationProvider):
    name = "test-pass"

    def check_supplier(self, profile):
        return CheckResult(AutoCheckStatus.PASSED, "Паспорт найден в реестре")

    def check_dealer(self, profile):
        return CheckResult(AutoCheckStatus.FAILED, "ИНН не найден")


class BrokenProvider(ManualVerificationProvider):
    def check_supplier(self, profile):
        raise ConnectionError("госсервис недоступен")


def test_submit_runs_manual_check_by_default(supplier, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        profile = _pending_supplier(supplier)
    profile.refresh_from_db()
    assert profile.auto_check_status == AutoCheckStatus.MANUAL
    assert "вручную" in profile.auto_check_message
    assert profile.auto_checked_at is not None


def test_custom_provider_from_settings(supplier, dealer, settings, django_capture_on_commit_callbacks):
    settings.VERIFICATION_PROVIDER = "tests.test_verification_checks.PassingProvider"
    with django_capture_on_commit_callbacks(execute=True):
        profile = _pending_supplier(supplier)
        services.submit_verification(dealer.dealer_profile, [("registration_certificate", pdf_file())])
    profile.refresh_from_db()
    assert profile.auto_check_status == AutoCheckStatus.PASSED
    dealer.dealer_profile.refresh_from_db()
    assert dealer.dealer_profile.auto_check_status == AutoCheckStatus.FAILED


def test_provider_failure_does_not_break_submission(supplier, settings, django_capture_on_commit_callbacks):
    settings.VERIFICATION_PROVIDER = "tests.test_verification_checks.BrokenProvider"
    with django_capture_on_commit_callbacks(execute=True):
        profile = _pending_supplier(supplier)
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.PENDING
    assert profile.auto_check_status == AutoCheckStatus.ERROR


# --- Админка ----------------------------------------------------------------------------------


def _admin_post(profile, ticks=True, **extra):
    data = {
        "user": profile.user_id,
        "work_type": "private",
        "passport_full_name": "Тестов Тест",
        "passport_number": "A1234567",
        "passport_expires_at": "2030-01-01",
        "_approve": "1",
    }
    if ticks:
        data.update({name: "on" for name, _l in SUPPLIER_CHECKLIST})
    data.update(extra)
    return data


def test_admin_save_and_approve_button(client, supplier, superuser):
    profile = _pending_supplier(supplier)
    url = reverse("admin:accounts_supplierprofile_change", args=[profile.pk])
    client.force_login(superuser)

    page = client.get(url).content.decode()
    assert "_approve" in page
    assert "Фото чёткое" in page  # чек-лист на странице

    client.post(url, _admin_post(profile, ticks=False))  # без чек-листа — не подтверждается
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.PENDING

    client.post(url, _admin_post(profile))
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.APPROVED
    assert profile.check_face_match


def test_manager_does_not_see_passport_data(client, supplier, manager):
    profile = _pending_supplier(supplier)
    profile.passport_number = "Z9988776"
    profile.save()
    client.force_login(manager)
    page = client.get(reverse("admin:accounts_supplierprofile_change", args=[profile.pk]))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Z9988776" not in html
    assert "_approve" not in html


def test_admin_trust_button_needs_visit_checklist(client, dealer, superuser):
    profile = make_verified(dealer).dealer_profile
    url = reverse("admin:accounts_dealerprofile_change", args=[profile.pk])
    data = {"user": profile.user_id, "legal_form": "ip", "_trust": "1"}
    client.force_login(superuser)

    client.post(url, data)
    profile.refresh_from_db()
    assert not profile.is_trusted

    data.update({name: "on" for name, _l in WAREHOUSE_VISIT_CHECKLIST}, visited_at="2026-11-30")
    client.post(url, data)
    profile.refresh_from_db()
    assert profile.is_trusted
    assert profile.visited_at == date(2026, 11, 30)
