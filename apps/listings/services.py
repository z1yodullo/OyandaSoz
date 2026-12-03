"""Бизнес-логика товаров дилера: подтверждение цен, правило 5/7 дней, сохранение карточки."""

import logging
from collections import defaultdict

from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from apps.accounts.models import VerificationStatus
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import Listing, ListingPhoto, hide_cutoff, stale_cutoff

logger = logging.getLogger(__name__)


def confirm_listings(dealer, listing_ids=None) -> int:
    """
    «Всё актуально»: подтверждает цены одной/нескольких карточек дилера или всех сразу.
    Чужие карточки не затрагиваются — фильтр всегда по dealer.
    """
    qs = Listing.objects.filter(dealer=dealer)
    if listing_ids is not None:
        qs = qs.filter(pk__in=listing_ids)
    return qs.update(confirmed_at=timezone.now(), stale_notified_at=None, hidden_notified_at=None)


@transaction.atomic
def save_listing(form, dealer, photos=()):
    """Сохраняет карточку из формы. Правка карточки дилером = подтверждение актуальности."""
    listing = form.save(commit=False)
    listing.dealer = dealer
    listing.confirmed_at = timezone.now()
    listing.stale_notified_at = None
    listing.hidden_notified_at = None
    listing.save()
    start = listing.photos.count()
    for i, image in enumerate(photos):
        ListingPhoto.objects.create(listing=listing, image=image, order=start + i)

    # товар мог начать подходить под открытые заявки — сообщим снабженцам и дилеру
    from apps.procurement.tasks import notify_about_new_listing

    transaction.on_commit(lambda: notify_about_new_listing.delay(listing.pk))
    return listing


def check_listing_freshness() -> dict:
    """
    Периодическая проверка (Celery Beat, раз в час):
    - 5+ дней без подтверждения → отметка и одно уведомление дилеру;
    - 7+ дней → отметка о скрытии и уведомление.
    Само скрытие из каталога делает `Listing.objects.visible()` по дате, задача на него не влияет.
    Уведомления группируются: одно на дилера, а не на каждую карточку.
    """
    now = timezone.now()
    base = Listing.objects.filter(
        is_active=True,
        dealer__verification_status=VerificationStatus.APPROVED,
        dealer__user__is_active=True,
    ).select_related("dealer__user")

    stale = list(
        base.filter(confirmed_at__lte=stale_cutoff(), confirmed_at__gt=hide_cutoff(), stale_notified_at__isnull=True)
    )
    hidden = list(base.filter(confirmed_at__lte=hide_cutoff(), hidden_notified_at__isnull=True))

    url = reverse("listings:dealer_list")
    for dealer, items in _group_by_dealer(stale).items():
        n = len(items)
        notify(
            dealer.user,
            NotificationKind.LISTING_STALE,
            ngettext(
                "%(n)s товар: цена может быть неактуальной",
                "%(n)s товаров: цена может быть неактуальной",
                n,
            )
            % {"n": n},
            _("Подтвердите цены кнопкой «Всё актуально», иначе через 2 дня товары скроются из каталога."),
            url=url,
            email=True,
        )
    for dealer, items in _group_by_dealer(hidden).items():
        n = len(items)
        notify(
            dealer.user,
            NotificationKind.LISTING_HIDDEN,
            ngettext("%(n)s товар скрыт из каталога", "%(n)s товаров скрыто из каталога", n) % {"n": n},
            _("Цены не подтверждались 7 дней. Нажмите «Всё актуально», чтобы вернуть товары в каталог."),
            url=url,
            email=True,
        )

    Listing.objects.filter(pk__in=[x.pk for x in stale]).update(stale_notified_at=now)
    Listing.objects.filter(pk__in=[x.pk for x in hidden]).update(
        hidden_notified_at=now, stale_notified_at=now
    )
    # дисциплина цен (рейтинг дилера): каждое скрытие по сроку — отдельное событие
    from apps.ratings.models import ListingHideEvent

    ListingHideEvent.objects.bulk_create([ListingHideEvent(listing=x, dealer=x.dealer) for x in hidden])
    result = {"stale": len(stale), "hidden": len(hidden)}
    logger.info("Проверка актуальности цен: %s", result)
    return result


def _group_by_dealer(listings):
    grouped = defaultdict(list)
    for item in listings:
        grouped[item.dealer].append(item)
    return grouped
