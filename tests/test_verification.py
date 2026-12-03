"""Верификация снабженцев и дилеров, значок «Проверенный дилер»."""

from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from apps.accounts import services
from apps.accounts.forms import DealerVerificationForm, SupplierVerificationForm
from apps.accounts.models import VerificationDocument, VerificationStatus
from apps.core.validators import validate_document_file
from apps.notifications.models import Notification

from .factories import DistrictFactory, StaffFactory, image_file, pdf_file

pytestmark = pytest.mark.django_db


def _supplier_form(user, data, files):
    return SupplierVerificationForm(data, MultiValueDict(files), instance=user.supplier_profile, user=user)


PASSPORT = {
    "passport_full_name": "Тестов Тест Тестович",
    "passport_number": "A1234567",
    "passport_expires_at": "2035-01-01",
}


def _passport_files(**extra):
    return {"passport_files": [image_file()], "selfie_files": [image_file("selfie.jpg")], **extra}


# --- Снабженец ----------------------------------------------------------------------


def test_company_supplier_needs_company_data(supplier):
    form = _supplier_form(
        supplier,
        {"work_type": "company", "phone": "+992 90 111 22 33", **PASSPORT},
        _passport_files(),
    )
    assert not form.is_valid()
    assert {"company_name", "company_inn", "company_address"} <= set(form.errors)


def test_private_supplier_needs_only_passport(supplier):
    form = _supplier_form(
        supplier,
        {"work_type": "private", "phone": "+992 90 111 22 33", "company_name": "лишнее", **PASSPORT},
        _passport_files(),
    )
    assert form.is_valid(), form.errors
    # для частного проекта данные фирмы не сохраняем
    assert form.cleaned_data["company_name"] == ""


def test_passport_is_required(supplier):
    form = _supplier_form(supplier, {"work_type": "private", "phone": "+992 90 111 22 33"}, {})
    assert not form.is_valid()
    assert "passport_files" in form.errors


def test_supplier_submits_via_view_and_files_go_to_private_storage(client, supplier, moderator, manager):
    client.force_login(supplier)
    response = client.post(
        reverse("accounts:verification"),
        {
            "work_type": "company",
            "company_name": "ООО Строй",
            "company_inn": "123456789",
            "company_address": "Душанбе, ул. Рудаки 1",
            "phone": "+992 90 111 22 33",
            **PASSPORT,
            "passport_files": [image_file("p1.jpg"), pdf_file("p2.pdf")],
            "selfie_files": [image_file("p3.jpg")],
        },
    )
    assert response.status_code == 302

    profile = supplier.supplier_profile
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.PENDING
    assert profile.submitted_at is not None
    assert profile.company_name == "ООО Строй"

    docs = VerificationDocument.objects.filter(user=supplier)
    assert docs.count() == 3
    assert docs.filter(doc_type=VerificationDocument.DocType.PASSPORT_SELFIE).count() == 1
    assert profile.passport_number == "A1234567"
    for doc in docs:
        path = Path(doc.file.path).resolve()
        assert Path(settings.PRIVATE_MEDIA_ROOT).resolve() in path.parents
        assert Path(settings.MEDIA_ROOT).resolve() not in path.parents
        # исходное имя файла не используется в пути
        assert not path.name.startswith(("p1", "p2", "p3"))

    # уведомление о новой заявке — тем, кто проверяет документы (модератор), а не всей команде
    assert Notification.objects.filter(recipient=moderator).exists()
    assert not Notification.objects.filter(recipient=manager).exists()


def test_cannot_resubmit_while_pending(client, supplier):
    profile = supplier.supplier_profile
    profile.verification_status = VerificationStatus.PENDING
    profile.save()

    with pytest.raises(services.VerificationError):
        services.submit_verification(profile, [("passport", image_file())])

    client.force_login(supplier)
    response = client.get(reverse("accounts:verification"))
    assert response.context["form"] is None


# --- Проверка админом -----------------------------------------------------------------


def _pending(user):
    profile = user.profile
    services.submit_verification(profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    return profile


def _tick_checklist(profile):
    from apps.accounts.verification import checklist_for

    for name, _label in checklist_for(profile):
        setattr(profile, name, True)
    profile.save()


def test_approve(supplier, superuser, django_capture_on_commit_callbacks):
    profile = _pending(supplier)
    _tick_checklist(profile)
    mail.outbox.clear()
    # письмо ставится в очередь только после коммита транзакции
    with django_capture_on_commit_callbacks(execute=True):
        services.approve_verification(profile, superuser)
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.APPROVED
    assert profile.reviewed_by == superuser
    assert len(mail.outbox) == 1


def test_reject_requires_reason_and_allows_resubmit(supplier, superuser):
    profile = _pending(supplier)
    with pytest.raises(services.VerificationError):
        services.reject_verification(profile, superuser, "   ")

    services.reject_verification(profile, superuser, "Фото паспорта нечитаемое")
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.REJECTED
    assert profile.rejection_reason == "Фото паспорта нечитаемое"
    assert profile.can_submit

    # повторная отправка сбрасывает причину отказа
    services.submit_verification(profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.PENDING
    assert profile.rejection_reason == ""


def test_cannot_approve_not_submitted(supplier, superuser):
    with pytest.raises(services.VerificationError):
        services.approve_verification(supplier.supplier_profile, superuser)


# --- Дилер ---------------------------------------------------------------------------


def _dealer_data():
    return {
        "legal_form": "ooo",
        "company_name": "Цемент Сервис",
        "inn": "987654321",
        "warehouse_address": "Душанбе, ул. Айни 10",
        "district": DistrictFactory(name="Сино").pk,
        "phone": "+992 92 555 44 33",
    }


def test_dealer_needs_all_documents(dealer):
    form = DealerVerificationForm(_dealer_data(), MultiValueDict(), instance=dealer.dealer_profile, user=dealer)
    assert not form.is_valid()
    assert {"inn_files", "registration_files", "warehouse_photos"} <= set(form.errors)


def test_dealer_warehouse_photos_must_be_images(dealer):
    files = {
        "inn_files": [pdf_file()],
        "registration_files": [pdf_file()],
        "warehouse_photos": [pdf_file("sklad.pdf")],
    }
    form = DealerVerificationForm(_dealer_data(), MultiValueDict(files), instance=dealer.dealer_profile, user=dealer)
    assert not form.is_valid()
    assert "warehouse_photos" in form.errors


def test_dealer_valid_form_collects_documents(dealer):
    files = {
        "inn_files": [pdf_file()],
        "registration_files": [pdf_file()],
        "warehouse_photos": [image_file("a.jpg"), image_file("b.jpg")],
    }
    form = DealerVerificationForm(_dealer_data(), MultiValueDict(files), instance=dealer.dealer_profile, user=dealer)
    assert form.is_valid(), form.errors
    types = [doc_type for doc_type, _f in form.documents()]
    assert types.count(VerificationDocument.DocType.WAREHOUSE_PHOTO) == 2
    assert len(types) == 4


def test_trusted_badge_only_for_verified_dealer(dealer, superuser):
    profile = dealer.dealer_profile
    with pytest.raises(services.VerificationError):
        services.grant_trusted_badge(profile, superuser)

    profile.verification_status = VerificationStatus.APPROVED
    profile.save()
    with pytest.raises(services.VerificationError):  # без чек-листа выезда — нельзя
        services.grant_trusted_badge(profile, superuser)

    from apps.accounts.verification import WAREHOUSE_VISIT_CHECKLIST

    for name, _label in WAREHOUSE_VISIT_CHECKLIST:
        setattr(profile, name, True)
    profile.visited_at = "2026-11-30"
    profile.save()
    services.grant_trusted_badge(profile, superuser)
    profile.refresh_from_db()
    assert profile.is_trusted and profile.trusted_by == superuser

    services.revoke_trusted_badge(profile, superuser)
    profile.refresh_from_db()
    assert not profile.is_trusted


# --- Проверка файлов -------------------------------------------------------------------


@pytest.mark.parametrize(
    "upload",
    [
        SimpleUploadedFile("virus.exe", b"MZ..."),
        SimpleUploadedFile("fake.jpg", b"this is not an image"),
        SimpleUploadedFile("fake.pdf", b"not a pdf"),
    ],
)
def test_bad_document_files_are_rejected(upload):
    with pytest.raises(ValidationError):
        validate_document_file(upload)


def test_too_large_document_is_rejected(settings):
    settings.DOCUMENT_MAX_UPLOAD_MB = 0
    with pytest.raises(ValidationError):
        validate_document_file(image_file())
