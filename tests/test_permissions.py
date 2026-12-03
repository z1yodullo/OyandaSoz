"""Права доступа: приватные документы, роли, менеджер, проверка в админке."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.checks import run_checks
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from apps.accounts import permissions as perms
from apps.accounts.documents import document_url
from apps.accounts.models import VerificationDocument, VerificationStatus
from apps.accounts.services import submit_verification
from apps.core.storage import PrivateFileSystemStorage

from .factories import StaffFactory, SupplierFactory, image_file, make_verified

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _admin_open_to_staff(settings):
    """
    Здесь проверяются права ВНУТРИ Django admin для сотрудников — вторая линия защиты на случай
    ADMIN_SUPERUSER_ONLY=False (по умолчанию в админку пускается только суперадмин).
    """
    settings.ADMIN_SUPERUSER_ONLY = False


@pytest.fixture
def document(supplier):
    submit_verification(
        supplier.supplier_profile, [(VerificationDocument.DocType.PASSPORT, image_file())]
    )
    return VerificationDocument.objects.get(user=supplier)


# --- Приватные документы ------------------------------------------------------------


def test_anonymous_redirected_to_login(client, document, superuser):
    response = client.get(document_url(document, superuser))
    assert response.status_code == 302
    assert reverse("account_login") in response["Location"]


@pytest.mark.parametrize("who", ["owner", "other_supplier", "dealer", "manager", "plain_staff"])
def test_document_hidden_from_non_admins(client, document, dealer, manager, who):
    user = {
        "owner": document.user,
        "other_supplier": SupplierFactory(),
        "dealer": dealer,
        "manager": manager,
        "plain_staff": StaffFactory(),
    }[who]
    client.force_login(user)
    response = client.get(document_url(document, user))
    assert response.status_code == 404


def test_superuser_can_open_document(client, document, superuser):
    client.force_login(superuser)
    response = client.get(document_url(document, superuser))
    assert response.status_code == 200
    assert response["Content-Type"] == "image/jpeg"
    assert response["Cache-Control"] == "private, no-store"
    assert b"".join(response.streaming_content)[:2] == b"\xff\xd8"  # сигнатура JPEG


def test_private_storage_has_no_public_url():
    with pytest.raises(ValueError):
        PrivateFileSystemStorage().url("verification/1/passport/x.jpg")


def test_media_url_does_not_serve_private_files(client, document):
    # даже зная путь, через /media/ приватный файл не получить
    response = client.get(f"/media/{document.file.name}")
    assert response.status_code == 404


def test_system_check_catches_private_inside_media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    assert "core.E001" in {e.id for e in run_checks()}


# --- Функции прав ---------------------------------------------------------------------


def test_demand_and_order_require_verified_supplier(supplier, dealer):
    assert not perms.can_create_demand(AnonymousUser())
    assert not perms.can_create_demand(supplier)
    assert not perms.can_place_order(supplier)
    assert not perms.can_create_demand(dealer)

    make_verified(supplier)
    supplier.refresh_from_db()
    assert perms.can_create_demand(supplier)
    assert perms.can_place_order(supplier)

    # заблокированный пользователь теряет права
    supplier.is_active = False
    assert not perms.can_create_demand(supplier)


def test_verified_supplier_required_decorator(supplier, dealer):
    @perms.verified_supplier_required
    def view(request):
        return HttpResponse("ok")

    rf = RequestFactory()

    def call(user):
        request = rf.get("/")
        request.user = user
        request.session = {}
        request._messages = type("M", (), {"add": lambda *a, **k: None})()
        return view(request)

    with pytest.raises(PermissionDenied):
        call(dealer)  # не та роль

    response = call(supplier)  # снабженец без верификации → на верификацию
    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:verification")

    make_verified(supplier)
    supplier.refresh_from_db()
    assert call(supplier).status_code == 200


def test_manager_group_permissions(manager):
    assert perms.is_team_member(manager)
    assert manager.has_perm("accounts.view_user")
    assert not manager.has_perm("accounts.view_verificationdocument")
    assert not manager.has_perm("accounts.change_supplierprofile")
    assert not manager.has_perm("django_celery_beat.change_periodictask")
    assert not perms.can_view_private_documents(manager)


# --- Кнопки проверки в админке ------------------------------------------------------------


def test_manager_cannot_approve_in_admin(client, document, manager):
    profile = document.user.supplier_profile
    client.force_login(manager)
    url = reverse("admin:accounts_supplierprofile_approve", args=[profile.pk])
    assert client.post(url).status_code == 403
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.PENDING


def test_superuser_approves_and_rejects_in_admin(client, document, superuser):
    profile = document.user.supplier_profile
    client.force_login(superuser)

    # страница профиля показывает документы
    change = client.get(reverse("admin:accounts_supplierprofile_change", args=[profile.pk]))
    assert change.status_code == 200
    assert "/private-docs/" in change.content.decode()  # временная ссылка на документ

    # отклонение без причины не проходит
    reject_url = reverse("admin:accounts_supplierprofile_reject", args=[profile.pk])
    assert client.post(reject_url, {"reason": ""}).status_code == 200
    client.post(reject_url, {"reason": "Нет страницы с пропиской"})
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.REJECTED

    # подтвердить отклонённый нельзя — только профиль на проверке
    client.post(reverse("admin:accounts_supplierprofile_approve", args=[profile.pk]))
    profile.refresh_from_db()
    assert profile.verification_status == VerificationStatus.REJECTED


def test_approve_requires_post(client, document, superuser):
    client.force_login(superuser)
    url = reverse("admin:accounts_supplierprofile_approve", args=[document.user.supplier_profile.pk])
    assert client.get(url).status_code == 405
