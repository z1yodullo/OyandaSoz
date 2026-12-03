"""
Оценки и уровни — сценарии: оценка только после «Завершён», один раз, 14 дней; 1–2★ с комментарием и
уведомлением; маскировка; запрет самооценки; флаг накрутки; что видят снабженец и дилер; права в панели.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditAction, AuditLog
from apps.notifications.models import Notification
from apps.orders import services as order_services
from apps.orders.models import Order, OrderStatus
from apps.ratings import services as ratings
from apps.ratings.models import DealerAssessment, DealerLevel, OrderReview, RatingSettings

from .factories import ListingFactory, verified_supplier

pytestmark = pytest.mark.django_db


def _completed_order(supplier_user=None, listing=None, **kw):
    order = order_services.create_order(
        supplier_user or verified_supplier(), listing or ListingFactory(price=Decimal("100")),
        quantity=Decimal("1"), delivery_address="Душанбе",
    )
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.COMPLETED, completed_at=timezone.now(), **kw)
    order.refresh_from_db()
    return order


def _post_review(client, order, **data):
    client.force_login(order.supplier.user)
    return client.post(reverse("ratings:review_order", args=[order.pk]), {"quality": 5, "service": 5, **data})


# --- Оценка снабженца -----------------------------------------------------------------------------


def test_review_only_after_completed_once_within_14_days(client):
    order = order_services.create_order(verified_supplier(), ListingFactory(), quantity=Decimal("1"), delivery_address="Д")
    _post_review(client, order)
    assert not OrderReview.objects.exists()  # ещё не завершён

    Order.objects.filter(pk=order.pk).update(status=OrderStatus.COMPLETED, completed_at=timezone.now())
    _post_review(client, order)
    _post_review(client, order, quality=1, comment="второй раз")
    assert OrderReview.objects.count() == 1 and OrderReview.objects.get().quality == 5

    late = _completed_order()
    Order.objects.filter(pk=late.pk).update(completed_at=timezone.now() - timedelta(days=15))
    _post_review(client, late)
    assert not OrderReview.objects.filter(order=late).exists()


def test_other_supplier_cannot_review(client):
    order = _completed_order()
    client.force_login(verified_supplier())
    assert client.post(reverse("ratings:review_order", args=[order.pk]), {"quality": 5, "service": 5}).status_code == 404


def test_low_rating_needs_comment_and_alerts_manager(client, manager):
    order = _completed_order(manager=manager)
    _post_review(client, order, quality=2)
    assert not OrderReview.objects.exists()
    _post_review(client, order, quality=2, comment="Марка не та, звоните +992 93 555 66 77")
    review = OrderReview.objects.get()
    assert "555" not in review.comment  # контакты замаскированы
    assert Notification.objects.filter(recipient=manager, title__startswith="Низкая оценка").exists()


def test_order_page_shows_form_then_result(client):
    order = _completed_order()
    client.force_login(order.supplier.user)
    html = client.get(reverse("orders:detail", args=[order.pk])).content.decode()
    assert "Оцените заказ" in html and 'name="quality"' in html
    _post_review(client, order)
    html = client.get(reverse("orders:detail", args=[order.pk])).content.decode()
    assert "Ваша оценка" in html and 'name="quality"' not in html


def test_self_dealing_blocked(client):
    listing = ListingFactory()
    dealer_user = listing.dealer.user
    dealer_user.phone = "+992 90 111-22-33"
    dealer_user.save()
    buyer = verified_supplier(phone="992901112233")
    order = _completed_order(supplier_user=buyer, listing=listing)
    with pytest.raises(ratings.RatingError):
        ratings.submit_review(order, buyer, quality=5, service=5)


def test_suspicious_fives_flagged(moderator):
    buyer = verified_supplier()
    listing = ListingFactory()
    for _ in range(3):
        ratings.submit_review(_completed_order(supplier_user=buyer, listing=listing), buyer, quality=5, service=5)
    assert OrderReview.objects.filter(is_flagged=True).count() == 1
    assert Notification.objects.filter(recipient=moderator, title__startswith="Подозрительные").exists()


# --- Что видят снабженец и дилер ------------------------------------------------------------------


def test_supplier_sees_level_and_rating_not_company(client, supplier):
    listing = ListingFactory()
    dealer = listing.dealer
    dealer.company_name, dealer.level, dealer.rating_avg, dealer.rating_count = "ООО Тайна", DealerLevel.EXPERIENCED, Decimal("4.6"), 7
    dealer.save()
    client.force_login(supplier)
    for url in (reverse("listings:catalog"), reverse("listings:detail", args=[listing.pk])):
        html = client.get(url).content.decode()
        assert "Опытный" in html and ("4,6" in html or "4.6" in html)
        assert "ООО Тайна" not in html


def test_dealer_sees_reviews_without_author(client):
    buyer = verified_supplier(first_name="Секретный", last_name="Покупатель")
    order = _completed_order(supplier_user=buyer)
    ratings.submit_review(order, buyer, quality=4, service=1, comment="Хороший цемент, но долго везли")
    hidden = _completed_order(listing=ListingFactory(dealer=order.dealer))
    review = ratings.submit_review(hidden, hidden.supplier.user, quality=3, service=3, comment="оскорбление")
    ratings.hide_comment(review, order.dealer.user, "оскорбление")

    client.force_login(order.dealer.user)
    html = client.get(reverse("ratings:dealer_reviews")).content.decode()
    assert "Хороший цемент" in html
    assert "Секретный" not in html and buyer.email not in html
    assert "оскорбление" not in html and "Комментарий скрыт модератором" in html


def test_dealer_level_page(client):
    dealer = ListingFactory().dealer
    client.force_login(dealer.user)
    html = client.get(reverse("ratings:dealer_level")).content.decode()
    assert "Мой уровень" in html and "<progress" in html and "Осталось 5 завершённых заказов" in html


# --- Сортировка -----------------------------------------------------------------------------------


def test_equal_price_higher_trust_first(client, supplier):
    low = ListingFactory(price=Decimal("100"))
    high = ListingFactory(price=Decimal("100"), product=low.product)
    type(low.dealer).objects.filter(pk=low.dealer_id).update(trust_score=40)
    type(high.dealer).objects.filter(pk=high.dealer_id).update(trust_score=90)
    client.force_login(supplier)
    page = client.get(reverse("listings:catalog"), {"sort": "price"}).context["page"]
    ids = [x.pk for x in page]
    assert ids.index(high.pk) < ids.index(low.pk)


# --- Панель ---------------------------------------------------------------------------------------


def test_panel_dealers_access_and_sort(client, manager, moderator, supplier):
    a, b = ListingFactory().dealer, ListingFactory().dealer
    type(a).objects.filter(pk=a.pk).update(trust_score=30)
    type(b).objects.filter(pk=b.pk).update(trust_score=70)
    for user in (manager, moderator):
        client.force_login(user)
        page = client.get(reverse("panel:dealers"), {"sort": "-trust", "reset": ""}).context["page"]
        assert [d.pk for d in page][:2] == [b.pk, a.pk]
        assert client.get(reverse("panel:dealer_detail", args=[a.pk])).status_code == 200
    client.force_login(manager)
    assert client.get(reverse("panel:dealer_reviews")).status_code == 403  # модерация — не для менеджера
    client.force_login(supplier)
    assert client.get(reverse("panel:dealers")).status_code == 404


def test_moderator_excludes_review_from_rating(client, moderator):
    order = _completed_order()
    review = ratings.submit_review(order, order.supplier.user, quality=1, service=5, comment="плохо")
    client.force_login(moderator)
    client.post(reverse("panel:dealer_review_moderate", args=[review.pk]), {"action": "exclude", "reason": "ошибка"})
    review.refresh_from_db()
    order.dealer.refresh_from_db()
    assert review.excluded and order.dealer.rating_count == 0
    assert AuditLog.objects.filter(action=AuditAction.REVIEW_MODERATED, actor=moderator).exists()


def test_only_superuser_freezes_level(client, superuser, manager):
    dealer = ListingFactory().dealer
    url = reverse("panel:dealer_freeze", args=[dealer.pk])
    client.force_login(manager)
    client.post(url, {"level": "newcomer", "reason": "проверка"})
    dealer.refresh_from_db()
    assert not dealer.level_frozen
    client.force_login(superuser)
    client.post(url, {"level": "newcomer", "reason": ""})  # без причины — нельзя
    dealer.refresh_from_db()
    assert not dealer.level_frozen
    client.post(url, {"level": "newcomer", "reason": "жалобы клиентов"})
    dealer.refresh_from_db()
    assert dealer.level_frozen and dealer.frozen_reason == "жалобы клиентов"
    assert AuditLog.objects.filter(action=AuditAction.DEALER_LEVEL, actor=superuser).exists()


def test_manager_assessment_in_order_card(client, manager, moderator):
    order = _completed_order()
    client.force_login(manager)
    html = client.get(reverse("panel:order_detail", args=[order.pk])).content.decode()
    assert "Внутренняя оценка дилера" in html
    client.post(reverse("panel:order_assess", args=[order.pk]),
                {"on_time": "yes", "matched": "no", "problematic": "yes", "comment": "привёз не ту марку"})
    a = DealerAssessment.objects.get(order=order)
    assert a.on_time and not a.matched and a.problematic and a.manager == manager
    client.force_login(moderator)
    assert client.post(reverse("panel:order_assess", args=[order.pk]), {"on_time": "yes"}).status_code == 403


def test_rating_settings_only_superuser(client, superuser, manager):
    client.force_login(manager)
    assert client.get(reverse("panel:settings_ratings")).status_code == 403
    client.force_login(superuser)
    form = client.get(reverse("panel:settings_ratings")).context["form"]
    data = {k: v for k, v in form.initial.items() if k not in ("id", "updated_at")}
    data["mid_orders"] = 3
    client.post(reverse("panel:settings_ratings"), data)
    assert RatingSettings.load().mid_orders == 3
