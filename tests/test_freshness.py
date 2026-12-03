"""Правило 5/7 дней: пометка, скрытие, уведомления, «Всё актуально»."""

from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone
from freezegun import freeze_time

from apps.accounts.models import VerificationStatus
from apps.listings import services
from apps.listings.models import Listing
from apps.notifications.models import Notification, NotificationKind

from .factories import ListingFactory, verified_dealer_profile

pytestmark = pytest.mark.django_db

NOW = "2026-12-01 12:00:00"


def _confirmed(days_ago, hours=0, **kwargs):
    return ListingFactory(confirmed_at=timezone.now() - timedelta(days=days_ago, hours=hours), **kwargs)


@freeze_time(NOW)
def test_visibility_and_stale_mark_by_age():
    fresh = _confirmed(4, hours=23)
    stale = _confirmed(5)
    almost_hidden = _confirmed(6, hours=23)
    hidden = _confirmed(7)

    visible = set(Listing.objects.visible().values_list("pk", flat=True))
    assert visible == {fresh.pk, stale.pk, almost_hidden.pk}

    flags = dict(Listing.objects.with_staleness().values_list("pk", "is_stale_value"))
    assert flags[fresh.pk] is False
    assert flags[stale.pk] is True
    assert flags[almost_hidden.pk] is True


def test_catalog_filter_does_not_depend_on_task():
    """Даже если задача ни разу не запускалась, 7-дневная карточка уже не видна."""
    with freeze_time(NOW) as frozen:
        listing = ListingFactory()
        frozen.tick(timedelta(days=7, seconds=1))
        assert listing.hidden_notified_at is None
        assert not Listing.objects.visible().filter(pk=listing.pk).exists()


@freeze_time(NOW)
@pytest.mark.parametrize(
    "kwargs",
    [
        {"is_active": False},
    ],
)
def test_inactive_listing_hidden(kwargs):
    listing = ListingFactory(**kwargs)
    assert not Listing.objects.visible().filter(pk=listing.pk).exists()


@freeze_time(NOW)
def test_unverified_dealer_listing_hidden():
    dealer = verified_dealer_profile()
    dealer.verification_status = VerificationStatus.PENDING
    dealer.save()
    listing = ListingFactory(dealer=dealer)
    assert not Listing.objects.visible().filter(pk=listing.pk).exists()


@freeze_time(NOW)
def test_inactive_catalog_position_hidden():
    listing = ListingFactory()
    listing.product.is_active = False
    listing.product.save()
    assert not Listing.objects.visible().filter(pk=listing.pk).exists()


@freeze_time(NOW)
def test_task_notifies_once_grouped_by_dealer(django_capture_on_commit_callbacks):
    dealer = verified_dealer_profile()
    a = _confirmed(5, dealer=dealer)
    b = _confirmed(6, dealer=dealer)
    gone = _confirmed(8, dealer=dealer)
    _confirmed(1, dealer=dealer)  # свежий — без уведомлений

    with django_capture_on_commit_callbacks(execute=True):
        result = services.check_listing_freshness()
    assert result == {"stale": 2, "hidden": 1}

    notes = Notification.objects.filter(recipient=dealer.user)
    assert notes.filter(kind=NotificationKind.LISTING_STALE).count() == 1  # одно на дилера
    assert notes.filter(kind=NotificationKind.LISTING_HIDDEN).count() == 1
    assert "2" in notes.get(kind=NotificationKind.LISTING_STALE).title
    assert len(mail.outbox) == 2

    for item in (a, b, gone):
        item.refresh_from_db()
    assert a.stale_notified_at and b.stale_notified_at and gone.hidden_notified_at

    # повторный запуск через час — ничего нового
    assert services.check_listing_freshness() == {"stale": 0, "hidden": 0}
    assert notes.count() == 2


@freeze_time(NOW)
def test_task_skips_unverified_and_inactive():
    dealer = verified_dealer_profile()
    dealer.verification_status = VerificationStatus.REJECTED
    dealer.save()
    _confirmed(6, dealer=dealer)
    _confirmed(6, is_active=False)
    assert services.check_listing_freshness() == {"stale": 0, "hidden": 0}


def test_confirm_restores_listing_and_resets_flags():
    with freeze_time(NOW) as frozen:
        listing = ListingFactory()
        frozen.tick(timedelta(days=8))
        services.check_listing_freshness()
        listing.refresh_from_db()
        assert listing.hidden_notified_at is not None
        assert not Listing.objects.visible().filter(pk=listing.pk).exists()

        assert services.confirm_listings(listing.dealer, [listing.pk]) == 1
        listing.refresh_from_db()
        assert listing.hidden_notified_at is None and listing.stale_notified_at is None
        assert Listing.objects.visible().filter(pk=listing.pk).exists()

        # после возврата цикл начинается заново: через 5 дней снова уведомление
        frozen.tick(timedelta(days=5))
        assert services.check_listing_freshness() == {"stale": 1, "hidden": 0}


@freeze_time(NOW)
def test_confirm_all_touches_only_own_listings():
    mine = _confirmed(6)
    other = _confirmed(6)
    assert services.confirm_listings(mine.dealer) == 1
    other.refresh_from_db()
    assert other.confirmed_at < timezone.now() - timedelta(days=5)


def test_seed_creates_periodic_task_once():
    from django.core.management import call_command
    from django_celery_beat.models import PeriodicTask

    call_command("seed_initial_data", stdout=None)
    call_command("seed_initial_data", stdout=None)
    tasks = PeriodicTask.objects.filter(task="apps.listings.tasks.check_listing_freshness")
    assert tasks.count() == 1
    assert tasks.get().interval.every == 1
