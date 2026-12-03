"""Рейтинги: байесовский рейтинг, trust score (веса, штрафы, бонусы), уровни — повышение, понижение, заморозка."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.notifications.models import Notification
from apps.orders import services as order_services
from apps.orders.models import CancelFault, Order, OrderStatus
from apps.ratings import scoring
from apps.ratings.models import DealerAssessment, DealerLevel, DealerScoreHistory, ListingHideEvent, OrderReview, RatingSettings

from .factories import ListingFactory, StaffFactory, verified_dealer_profile, verified_supplier

pytestmark = pytest.mark.django_db


def _orders(dealer, n, status=OrderStatus.COMPLETED, **extra):
    listing = ListingFactory(dealer=dealer)
    result = []
    for _ in range(n):
        order = order_services.create_order(verified_supplier(), listing, quantity=Decimal("1"), delivery_address="Д")
        Order.objects.filter(pk=order.pk).update(status=status, completed_at=timezone.now(), **extra)
        order.refresh_from_db()
        result.append(order)
    return result


def _review(order, quality=5, service=5, **kw):
    return OrderReview.objects.create(order=order, supplier=order.supplier, dealer=order.dealer,
                                      quality=quality, service=service, **kw)


def test_bayes_rating():
    assert scoring.bayes_rating(Decimal(5), 1, Decimal("3.5"), 5) == Decimal("3.75")  # одна пятёрка — не 5.0
    assert scoring.bayes_rating(Decimal(100), 20, Decimal("3.5"), 5) == Decimal("4.70")
    assert scoring.bayes_rating(Decimal(0), 0, Decimal("3.5"), 5) == Decimal("3.50")


def test_new_verified_dealer_score():
    dealer = verified_dealer_profile()
    b = scoring.compute(dealer)
    # 30·(3.5−1)/4 + 20·0.7 + 0 + 15 + 10 = 57.75
    assert b.trust_score == 58 and b.level == DealerLevel.NEWCOMER
    dealer.is_trusted = True
    assert scoring.compute(dealer).trust_score == 68  # + «Проверенный дилер»


def test_weights_from_settings():
    dealer = verified_dealer_profile()
    s = RatingSettings.load()
    s.bonus_verified = Decimal("0")
    s.save()
    assert scoring.compute(dealer).trust_score == 48


def test_raw_average_vs_bayes_and_excluded():
    dealer = verified_dealer_profile()
    orders = _orders(dealer, 3)
    _review(orders[0], 5)
    _review(orders[1], 4)
    _review(orders[2], 1, excluded=True)  # исключена модератором
    b = scoring.compute(dealer)
    assert b.rating_count == 2 and b.rating_avg == Decimal("4.50")
    assert b.rating_bayes == Decimal("3.79")  # (17.5 + 9) / 7


def test_penalties_and_discipline():
    dealer = verified_dealer_profile()
    base = scoring.compute(dealer).trust_score
    _orders(dealer, 1, status=OrderStatus.CANCELLED, cancel_fault=CancelFault.DEALER)
    _orders(dealer, 1, status=OrderStatus.CANCELLED, cancel_fault=CancelFault.CLIENT)  # не штрафуется
    assert scoring.compute(dealer).trust_score == base - 8

    listing = ListingFactory(dealer=dealer)
    for _ in range(5):
        ListingHideEvent.objects.create(listing=listing, dealer=dealer)
    b = scoring.compute(dealer)
    assert b.hides_90d == 5 and b.trust_score == base - 8 - 15  # дисциплина цен — 0 баллов


def test_manager_assessments_and_problems():
    dealer = verified_dealer_profile()
    order = _orders(dealer, 1)[0]
    DealerAssessment.objects.create(order=order, dealer=dealer, manager=StaffFactory(),
                                    on_time=False, matched=False, problematic=True)
    b = scoring.compute(dealer)
    # доли: (0 + 0.7·3)/(1+3) = 0.525 → 20·0.525 = 10.5 вместо 14; штраф за проблемный −5; опыт +0.5
    assert b.problems_recent == 1
    assert b.trust_score == round(18.75 + 10.5 + 0.5 + 15 + 10 - 5)


def test_level_up_and_down_with_notifications():
    dealer = verified_dealer_profile()
    orders = _orders(dealer, 5)
    for o in orders:
        _review(o, 5)
    b = scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert b.rating_bayes == Decimal("4.25") and dealer.level == DealerLevel.EXPERIENCED
    assert dealer.trust_score >= 60 and dealer.completed_orders == 5
    assert Notification.objects.filter(recipient=dealer.user, title__contains="Опытный").exists()
    assert DealerScoreHistory.objects.filter(dealer=dealer, date=timezone.localdate()).exists()

    # жалобы роняют рейтинг и trust score — уровень понижается
    for o in _orders(dealer, 4):
        _review(o, 1)
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert dealer.level == DealerLevel.NEWCOMER
    assert Notification.objects.filter(recipient=dealer.user, title__contains="понижен").exists()


def test_expert_requires_trusted_badge_and_no_recent_problems():
    dealer = verified_dealer_profile()
    for o in _orders(dealer, 20):
        _review(o, 5)
    s = RatingSettings.load()
    assert scoring.compute(dealer).level == DealerLevel.EXPERIENCED  # без значка — не эксперт
    dealer.is_trusted = True
    dealer.save()
    assert scoring.compute(dealer, s).level == DealerLevel.EXPERT
    order = Order.objects.filter(dealer=dealer).first()
    DealerAssessment.objects.create(order=order, dealer=dealer, manager=StaffFactory(),
                                    on_time=True, matched=True, problematic=True)
    assert scoring.compute(dealer, s).level == DealerLevel.EXPERIENCED  # проблемный заказ за 30 дней


def test_frozen_level_not_changed_automatically():
    dealer = verified_dealer_profile()
    dealer.level, dealer.level_frozen = DealerLevel.NEWCOMER, True
    dealer.save()
    for o in _orders(dealer, 5):
        _review(o, 5)
    scoring.recalculate(dealer)
    dealer.refresh_from_db()
    assert dealer.level == DealerLevel.NEWCOMER and dealer.trust_score >= 60


def test_old_penalties_expire():
    dealer = verified_dealer_profile()
    base = scoring.compute(dealer).trust_score
    _orders(dealer, 1, status=OrderStatus.CANCELLED, cancel_fault=CancelFault.DEALER)
    later = timezone.now() + timedelta(days=181)
    assert scoring.compute(dealer, now=later).trust_score == base


def test_completing_order_requests_review_and_recalcs(django_capture_on_commit_callbacks, manager):
    order = order_services.create_order(verified_supplier(), ListingFactory(price=Decimal("100")),
                                        quantity=Decimal("1"), delivery_address="Д")
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.DELIVERED)
    order.refresh_from_db()
    order_services.add_payment(order, "balance", order.client_total, manager)
    with django_capture_on_commit_callbacks(execute=True):
        order_services.change_status(order, OrderStatus.COMPLETED, manager)
    order.refresh_from_db()
    assert order.completed_at is not None
    assert Notification.objects.filter(recipient=order.supplier.user, title__startswith="Оцените заказ").exists()
    order.dealer.refresh_from_db()
    assert order.dealer.completed_orders == 1 and order.dealer.score_updated_at is not None


def test_cancel_fault_recorded(manager):
    order = order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("1"), delivery_address="Д")
    order_services.change_status(order, OrderStatus.CANCELLED, manager, "Нет товара", cancel_fault=CancelFault.DEALER)
    order.refresh_from_db()
    assert order.cancel_fault == CancelFault.DEALER
    own = order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("1"), delivery_address="Д")
    order_services.cancel_by_supplier(own, own.supplier.user)
    own.refresh_from_db()
    assert own.cancel_fault == CancelFault.CLIENT
