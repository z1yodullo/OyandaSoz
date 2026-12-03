"""
Доработки: повторное открытие заявки после отмены (15), запас при понижении уровня (10), слабые признаки
самооценки (11), споры дилера (12), пересчёт без Celery (14), шифрование документов (5), скорость (16).
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.checks import run_checks
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import VerificationDocument
from apps.accounts.services import submit_verification
from apps.audit.models import AuditAction, AuditLog
from apps.core import crypto
from apps.notifications.models import Notification
from apps.orders import services as order_services
from apps.orders.models import CancelFault, Order, OrderStatus
from apps.orders.reports import build_summary
from apps.procurement import services as demand_services
from apps.procurement.models import DemandStatus, OfferStatus
from apps.ratings import scoring
from apps.ratings import services as ratings
from apps.ratings.models import DealerLevel, Dispute, OrderReview, RatingSettings

from .factories import DemandFactory, ListingFactory, SupplierFactory, image_file, verified_supplier

pytestmark = pytest.mark.django_db


def _completed(dealer=None, supplier_user=None):
    listing = ListingFactory(dealer=dealer) if dealer else ListingFactory()
    order = order_services.create_order(supplier_user or verified_supplier(), listing, quantity=Decimal("1"),
                                        delivery_address="Д")
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.COMPLETED, completed_at=timezone.now())
    order.refresh_from_db()
    return order


# --- 15. Заявка снова открыта после отмены заказа -------------------------------------------------


@pytest.mark.parametrize("fault, chosen_status", [(CancelFault.CLIENT, OfferStatus.ACTIVE),
                                                  (CancelFault.DEALER, OfferStatus.WITHDRAWN)])
def test_cancelled_order_reopens_demand(manager, fault, chosen_status):
    chosen_listing = ListingFactory()
    other_listing = ListingFactory(product=chosen_listing.product)
    demand = DemandFactory(product=chosen_listing.product)
    chosen = demand_services.make_offer(chosen_listing.dealer, demand, chosen_listing)
    other = demand_services.make_offer(other_listing.dealer, demand, other_listing)
    order = order_services.create_order(demand.supplier.user, chosen_listing, quantity=demand.quantity,
                                        delivery_address="Д", demand=demand)
    order_services.change_status(order, OrderStatus.CANCELLED, manager, "сорвалось", cancel_fault=fault)
    demand.refresh_from_db()
    chosen.refresh_from_db()
    other.refresh_from_db()
    assert demand.status == DemandStatus.OPEN and demand.closed_at is None
    assert other.status == OfferStatus.ACTIVE and chosen.status == chosen_status
    assert Notification.objects.filter(recipient=demand.supplier.user, title__contains="снова открыта").exists()
    assert Notification.objects.filter(recipient=other.dealer.user, title__contains="снова открыта").exists()


# --- 10. Запас при понижении уровня ---------------------------------------------------------------


def test_level_hysteresis():
    dealer = ListingFactory().dealer
    for _ in range(5):
        o = _completed(dealer)
        OrderReview.objects.create(order=o, supplier=o.supplier, dealer=dealer, quality=5, service=5)
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    trust = dealer.trust_score
    assert dealer.level == DealerLevel.EXPERIENCED

    s = RatingSettings.load()
    s.mid_trust = trust + 3  # чуть выше текущего — в пределах запаса 5: уровень держится
    s.save()
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert dealer.level == DealerLevel.EXPERIENCED

    s.mid_trust = trust + 6  # ниже «порог − запас» — понижение
    s.save()
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert dealer.level == DealerLevel.NEWCOMER

    s.mid_trust = trust + 3  # для повышения запас не действует — нужен полный порог
    s.save()
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert dealer.level == DealerLevel.NEWCOMER


# --- 11. Слабые признаки связи снабженца и дилера -------------------------------------------------


def test_shared_ip_flags_review(moderator):
    order = _completed()
    for user in (order.supplier.user, order.dealer.user):
        AuditLog.objects.create(action=AuditAction.LOGIN, actor=user, actor_email=user.email, ip="10.20.30.40")
    review = ratings.submit_review(order, order.supplier.user, quality=5, service=5)
    review.refresh_from_db()
    assert review.is_flagged and "одного IP" in review.flag_reason
    assert Notification.objects.filter(recipient=moderator, title__startswith="Подозрительные").exists()


def test_corporate_domain_flags_but_public_does_not():
    listing = ListingFactory()
    dealer_user = listing.dealer.user
    dealer_user.email = "sklad@stroyfirma.tj"
    dealer_user.save()
    buyer = verified_supplier(email="buyer@stroyfirma.tj")
    review = ratings.submit_review(_completed(listing.dealer, buyer), buyer, quality=4, service=4)
    assert review.is_flagged and "домен" in review.flag_reason
    assert ratings.weak_link_signals(_completed().supplier, ListingFactory().dealer) == []  # example.com — публичный


# --- 12. Споры дилера -----------------------------------------------------------------------------


def test_review_dispute_accepted_excludes_rating(client, moderator):
    order = _completed()
    review = ratings.submit_review(order, order.supplier.user, quality=1, service=5, comment="плохо")
    client.force_login(order.dealer.user)
    client.post(reverse("ratings:dispute_review", args=[review.pk]), {"text": "коротко"})
    assert not Dispute.objects.exists()  # слишком коротко
    client.post(reverse("ratings:dispute_review", args=[review.pk]), {"text": "Поставили не ту марку по ошибке клиента"})
    dispute = Dispute.objects.get()
    assert Notification.objects.filter(recipient=moderator, title__startswith="Дилер оспаривает").exists()
    client.post(reverse("ratings:dispute_review", args=[review.pk]), {"text": "ещё раз, тот же спор"})
    assert Dispute.objects.count() == 1  # один спор на оценку

    client.force_login(moderator)
    client.post(reverse("panel:dealer_dispute_resolve", args=[dispute.pk]), {"decision": "reject"})
    dispute.refresh_from_db()
    assert dispute.status == Dispute.Status.OPEN  # отказ — только с объяснением
    client.post(reverse("panel:dealer_dispute_resolve", args=[dispute.pk]), {"decision": "accept"})
    dispute.refresh_from_db()
    review.refresh_from_db()
    assert dispute.status == Dispute.Status.ACCEPTED and review.excluded
    assert Notification.objects.filter(recipient=order.dealer.user, title__startswith="Спор принят").exists()
    assert AuditLog.objects.filter(action=AuditAction.DISPUTE_RESOLVED, actor=moderator).exists()


def test_cancel_dispute_and_rules(client, manager, moderator):
    order = order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("1"), delivery_address="Д")
    order_services.change_status(order, OrderStatus.CANCELLED, manager, "нет товара", cancel_fault=CancelFault.DEALER)
    other_dealer = ListingFactory().dealer
    with pytest.raises(ratings.RatingError):
        ratings.open_dispute(other_dealer, order=order, text="Это вообще не мой заказ, но всё же")
    client.force_login(order.dealer.user)
    html = client.get(reverse("orders:dealer_detail", args=[order.pk])).content.decode()
    assert "Отменён по вашей вине" in html
    client.post(reverse("ratings:dispute_cancel", args=[order.pk]), {"text": "Клиент сам отказался по телефону"})
    dispute = Dispute.objects.get(kind=Dispute.Kind.CANCEL)
    ratings.resolve_dispute(dispute, moderator, accept=True)
    order.refresh_from_db()
    assert order.cancel_fault == CancelFault.OTHER

    client_fault = order_services.create_order(verified_supplier(), ListingFactory(dealer=order.dealer),
                                               quantity=Decimal("1"), delivery_address="Д")
    order_services.change_status(client_fault, OrderStatus.CANCELLED, manager, "клиент", cancel_fault=CancelFault.CLIENT)
    with pytest.raises(ratings.RatingError):
        ratings.open_dispute(order.dealer, order=client_fault, text="Нечего оспаривать, вина клиента")


def test_disputes_page_only_for_moderators(client, manager, moderator):
    client.force_login(manager)
    assert client.get(reverse("panel:dealer_disputes")).status_code == 403
    client.force_login(moderator)
    assert client.get(reverse("panel:dealer_disputes")).status_code == 200


# --- 14. Пересчёт без Celery ----------------------------------------------------------------------


def test_recalc_runs_inline_when_queue_is_down(monkeypatch, django_capture_on_commit_callbacks):
    from apps.ratings import tasks

    def broken(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(tasks.recalc_dealer, "delay", broken)
    order = _completed()
    with django_capture_on_commit_callbacks(execute=True):
        ratings.submit_review(order, order.supplier.user, quality=5, service=5)
    order.dealer.refresh_from_db()
    assert order.dealer.rating_count == 1 and order.dealer.score_updated_at is not None


def test_stale_scores_refreshed_on_page_open(client):
    dealer = ListingFactory().dealer
    type(dealer).objects.filter(pk=dealer.pk).update(score_updated_at=timezone.now() - timedelta(days=3), trust_score=0)
    client.force_login(dealer.user)
    client.get(reverse("ratings:dealer_level"))
    dealer.refresh_from_db()
    assert dealer.trust_score > 0 and timezone.now() - dealer.score_updated_at < timedelta(minutes=1)


# --- 5. Шифрование документов ---------------------------------------------------------------------


@pytest.fixture
def document():
    supplier = SupplierFactory()
    submit_verification(supplier.supplier_profile, [(VerificationDocument.DocType.PASSPORT, image_file())])
    return VerificationDocument.objects.get(user=supplier)


def test_documents_encrypted_on_disk_and_served_decrypted(client, superuser, document):
    from apps.accounts.documents import document_url

    raw = document.file.storage.read_raw(document.file.name)
    assert crypto.is_encrypted(raw) and b"\xff\xd8" not in raw[:64]  # на диске — не JPEG
    client.force_login(superuser)
    body = b"".join(client.get(document_url(document, superuser)).streaming_content)
    assert body[:2] == b"\xff\xd8"  # отдаётся исходный JPEG


def test_legacy_plain_file_readable_and_command_encrypts(document):
    from django.core.management import call_command

    storage, name = document.file.storage, document.file.name
    plain = crypto.decrypt(storage.read_raw(name))
    path = storage.path(name)
    with open(path, "wb") as fh:  # имитируем старый, незашифрованный файл
        fh.write(plain)
    assert document.file.storage.open(name).read() == plain
    call_command("encrypt_documents", stdout=None)
    assert crypto.is_encrypted(storage.read_raw(name))
    assert storage.open(name).read() == plain


def test_wrong_key_cannot_decrypt(document, settings):
    raw = document.file.storage.read_raw(document.file.name)
    settings.DOCUMENTS_ENCRYPTION_KEY = crypto.generate_key()
    with pytest.raises(ValueError):
        crypto.decrypt(raw)


def test_deploy_check_wants_explicit_key(settings):
    settings.DOCUMENTS_ENCRYPTION_KEY = ""
    assert "core.W003" in {m.id for m in run_checks(include_deployment_checks=True)}
    settings.DOCUMENTS_ENCRYPTION_KEY = crypto.generate_key()
    assert "core.W003" not in {m.id for m in run_checks(include_deployment_checks=True)}


# --- 16. Скорость ---------------------------------------------------------------------------------


def test_counters_cached_and_invalidated(manager):
    from apps.panel.services import counters

    first = counters(manager)
    with CaptureQueriesContext(connection) as ctx:
        assert counters(manager) == first
    assert len([q for q in ctx.captured_queries if "COUNT" in q["sql"].upper()]) == 0  # из кэша
    order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("1"), delivery_address="Д")
    assert counters(manager)["orders"] == first["orders"] + 1  # новый заказ сбросил кэш


def test_summary_in_sql_matches_model_properties(manager):
    orders = [_completed() for _ in range(2)]
    open_order = order_services.create_order(verified_supplier(), ListingFactory(price=Decimal("333.33")),
                                             quantity=Decimal("3"), delivery_address="Д")
    order_services.add_payment(open_order, "prepayment", Decimal("100"), manager)
    cancelled = order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("2"), delivery_address="Д")
    order_services.change_status(cancelled, OrderStatus.CONFIRMED, manager)
    order_services.add_payment(cancelled, "prepayment", Decimal("50"), manager)
    order_services.change_status(cancelled, OrderStatus.CANCELLED, manager, "отмена", cancel_fault=CancelFault.CLIENT)

    today = timezone.localdate()
    s = build_summary(today, today)
    live = Order.objects.exclude(status=OrderStatus.COMPLETED)
    assert s.client_debt == sum(o.client_due for o in live if o.status != OrderStatus.CANCELLED)
    assert s.dealer_debt == sum(o.dealer_due for o in live if o.status != OrderStatus.CANCELLED)
    assert s.refund_debt == Decimal("50.00")
    expected_goods = sum(o.goods_total for o in Order.objects.exclude(status=OrderStatus.CANCELLED))
    assert s.goods_total == expected_goods and len(orders) == 2
    assert {o.pk for o in s.debtors} >= {open_order.pk, cancelled.pk}


def test_trigram_indexes_exist():
    with connection.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE indexname LIKE 'trgm_%%'")
        names = {row[0] for row in cur.fetchall()}
    assert {"trgm_accounts_user_email", "trgm_orders_order_title", "trgm_catalog_product_name"} <= names
