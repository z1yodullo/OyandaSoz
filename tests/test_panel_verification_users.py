"""
Этап 4 панели: верификация (очередь, документы по правам, чек-лист, подтвердить/отклонить с причиной,
выезд на склад и значок) и пользователи (поиск, карточка, блокировка с причиной, предложение блокировки).
"""

import pytest
from django.urls import reverse

from apps.accounts.models import VerificationDocument, VerificationStatus
from apps.accounts.services import submit_verification
from apps.audit.models import AuditAction, AuditLog
from apps.notifications.models import Notification

from .factories import PASSWORD, ListingFactory, SupplierFactory, image_file, verified_dealer_profile

pytestmark = pytest.mark.django_db

SUPPLIER_CHECKS = {"check_photo_clear": "on", "check_face_match": "on", "check_name_match": "on",
                   "check_passport_valid": "on"}
VISIT_CHECKS = {"visit_address_ok": "on", "visit_photos_ok": "on", "visit_stock_ok": "on", "visit_contact_ok": "on"}


@pytest.fixture
def pending_supplier():
    supplier = SupplierFactory(first_name="Фарход", last_name="Каримов")
    profile = supplier.supplier_profile
    profile.passport_full_name = "Каримов Фарход"
    profile.passport_number = "A1234567"
    profile.save()
    submit_verification(profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    profile.refresh_from_db()
    return profile


def _detail(profile, kind="supplier"):
    return reverse("panel:verification_detail", args=[kind, profile.pk])


# --- Верификация: доступ --------------------------------------------------------------------------


def test_verification_access(client, moderator, manager, superuser, pending_supplier):
    for user, code in ((moderator, 200), (superuser, 200), (manager, 403)):
        client.force_login(user)
        assert client.get(reverse("panel:verification")).status_code == code
        assert client.get(_detail(pending_supplier)).status_code == code


def test_queue_shows_pending_oldest_first(client, moderator, pending_supplier):
    client.force_login(moderator)
    html = client.get(reverse("panel:verification")).content.decode()
    assert "Фарход Каримов" in html and "На проверке" in html
    html = client.get(reverse("panel:verification"), {"tab": "approved"}).content.decode()
    assert "Фарход Каримов" not in html


def test_detail_shows_documents_and_passport_to_moderator(client, moderator, pending_supplier):
    client.force_login(moderator)
    html = client.get(_detail(pending_supplier)).content.decode()
    assert "/private-docs/" in html and "A1234567" in html and "Каримов Фарход" in html
    assert 'data-confirm-reason="reason"' in html  # отклонить — только с причиной


def test_new_submission_notifies_verifiers_with_panel_link(moderator, manager, pending_supplier):
    # заявка из фикстуры создана до появления модератора — отправим ещё одну
    supplier = SupplierFactory()
    submit_verification(supplier.supplier_profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    note = Notification.objects.filter(recipient=moderator).latest("pk")
    assert note.url == _detail(supplier.supplier_profile)
    assert not Notification.objects.filter(recipient=manager).exists()


# --- Верификация: решения -------------------------------------------------------------------------


def test_approve_needs_full_checklist(client, moderator, pending_supplier):
    client.force_login(moderator)
    url = reverse("panel:verification_review", args=["supplier", pending_supplier.pk])
    client.post(url, {"check_photo_clear": "on", "_approve": "1"})
    pending_supplier.refresh_from_db()
    assert pending_supplier.verification_status == VerificationStatus.PENDING
    assert pending_supplier.check_photo_clear  # отметка сохранилась

    client.post(url, {**SUPPLIER_CHECKS, "_approve": "1"})
    pending_supplier.refresh_from_db()
    assert pending_supplier.verification_status == VerificationStatus.APPROVED
    assert pending_supplier.reviewed_by == moderator
    assert AuditLog.objects.filter(action=AuditAction.VERIFICATION_APPROVED, actor=moderator).exists()


def test_reject_requires_reason(client, moderator, pending_supplier):
    client.force_login(moderator)
    url = reverse("panel:verification_reject", args=["supplier", pending_supplier.pk])
    client.post(url, {"reason": ""})
    pending_supplier.refresh_from_db()
    assert pending_supplier.verification_status == VerificationStatus.PENDING
    client.post(url, {"reason": "Фото размыто"})
    pending_supplier.refresh_from_db()
    assert pending_supplier.verification_status == VerificationStatus.REJECTED
    assert pending_supplier.rejection_reason == "Фото размыто"


def test_dealer_visit_checklist_and_badge(client, moderator):
    dealer = verified_dealer_profile()
    client.force_login(moderator)
    url = reverse("panel:verification_visit", args=[dealer.pk])
    client.post(url, {**VISIT_CHECKS, "_trust": "1"})  # без даты выезда значок не выдаётся
    dealer.refresh_from_db()
    assert not dealer.is_trusted and dealer.visit_address_ok

    client.post(url, {**VISIT_CHECKS, "visited_at": "2026-11-20", "visit_notes": "Всё на месте", "_trust": "1"})
    dealer.refresh_from_db()
    assert dealer.is_trusted and dealer.trusted_by == moderator and dealer.visit_notes == "Всё на месте"

    client.post(reverse("panel:verification_untrust", args=[dealer.pk]))
    dealer.refresh_from_db()
    assert not dealer.is_trusted


def test_visit_queue(client, moderator):
    dealer = verified_dealer_profile()
    dealer.company_name = "Склад Душанбе"
    dealer.save()
    client.force_login(moderator)
    html = client.get(reverse("panel:verification"), {"tab": "visit"}).content.decode()
    assert "Склад Душанбе" in html


# --- Пользователи ---------------------------------------------------------------------------------


def test_users_access_and_search(client, manager, moderator):
    supplier = SupplierFactory(first_name="Зарина", phone="+992 91 222-33-44")
    for user in (manager, moderator):
        client.force_login(user)
        html = client.get(reverse("panel:users"), {"q": "91 222 33"}).content.decode()
        assert "Зарина" in html
        assert client.get(reverse("panel:user_detail", args=[supplier.pk])).status_code == 200
    # сотрудники в этом разделе не показываются
    assert client.get(reverse("panel:user_detail", args=[manager.pk])).status_code == 404


def test_user_detail_order_history(client, manager):
    from decimal import Decimal

    from apps.orders import services as order_services

    from .factories import verified_supplier

    buyer = verified_supplier()
    order = order_services.create_order(buyer, ListingFactory(price=Decimal("100")), quantity=Decimal("5"),
                                        delivery_address="Душанбе")
    client.force_login(manager)
    html = client.get(reverse("panel:user_detail", args=[buyer.pk])).content.decode()
    assert order.number in html and reverse("panel:order_detail", args=[order.pk]) in html


def test_moderator_blocks_with_reason_and_user_sees_it(client, raw_client, moderator):
    from allauth.account.models import EmailAddress

    supplier = SupplierFactory()
    EmailAddress.objects.create(user=supplier, email=supplier.email, verified=True, primary=True)
    client.force_login(moderator)
    url = reverse("panel:user_block", args=[supplier.pk])
    client.post(url, {"reason": ""})
    supplier.refresh_from_db()
    assert supplier.is_active  # без причины — нет

    client.post(url, {"reason": "Спам в чате"})
    supplier.refresh_from_db()
    assert not supplier.is_active and supplier.blocked_reason == "Спам в чате" and supplier.blocked_by == moderator
    entry = AuditLog.objects.get(action=AuditAction.USER_BLOCKED, object_id=str(supplier.pk))
    assert entry.details["reason"] == "Спам в чате"

    # при входе с верным паролем — причина блокировки
    response = raw_client.post(reverse("account_login"), {"login": supplier.email, "password": PASSWORD}, follow=True)
    html = response.content.decode()
    assert "Аккаунт заблокирован" in html and "Спам в чате" in html
    assert "_auth_user_id" not in raw_client.session
    # с неверным — обычное сообщение, без причины
    response = raw_client.post(reverse("account_login"), {"login": supplier.email, "password": "wrong"})
    assert "Спам в чате" not in response.content.decode()

    client.post(reverse("panel:user_unblock", args=[supplier.pk]))
    supplier.refresh_from_db()
    assert supplier.is_active and supplier.blocked_reason == ""


def test_blocked_dealer_listings_hidden_and_session_dropped(client, moderator):
    from apps.listings.models import Listing

    listing = ListingFactory()
    dealer_user = listing.dealer.user
    from django.test import Client

    dealer_client = Client()
    dealer_client.force_login(dealer_user)
    client.force_login(moderator)
    client.post(reverse("panel:user_block", args=[dealer_user.pk]), {"reason": "Подделка документов"})
    assert not Listing.objects.visible().filter(pk=listing.pk).exists()
    response = dealer_client.get(reverse("accounts:profile"))
    assert response.status_code == 302  # открытая сессия больше не работает


def test_manager_cannot_block_but_can_propose(client, manager, moderator, superuser):
    supplier = SupplierFactory()
    client.force_login(manager)
    assert client.post(reverse("panel:user_block", args=[supplier.pk]), {"reason": "x"}).status_code == 403
    html = client.get(reverse("panel:user_detail", args=[supplier.pk])).content.decode()
    assert "Предложить блокировку" in html and reverse("panel:user_block", args=[supplier.pk]) not in html

    client.post(reverse("panel:user_propose_block", args=[supplier.pk]), {"reason": "Грубит менеджерам"})
    supplier.refresh_from_db()
    assert supplier.is_active
    note = Notification.objects.get(recipient=moderator)
    assert "Грубит менеджерам" in note.text and note.url == reverse("panel:user_detail", args=[supplier.pk])
    assert Notification.objects.filter(recipient=superuser).exists()
    assert AuditLog.objects.filter(action=AuditAction.BLOCK_PROPOSED, actor=manager).exists()


def test_moderator_cannot_block_staff(moderator, manager):
    from apps.accounts.services import VerificationError, block_user

    with pytest.raises(VerificationError):
        block_user(manager, moderator, "проверка")
