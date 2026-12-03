"""Пересчёт рейтинга, trust score и уровня дилеров (после событий и раз в сутки для всех)."""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def recalc_dealer(dealer_id: int):
    from apps.accounts.models import DealerProfile

    from .scoring import recalculate

    dealer = DealerProfile.objects.filter(pk=dealer_id).first()
    if dealer is not None:
        recalculate(dealer)


@shared_task
def recalc_all_dealers() -> int:
    """Раз в сутки: «скользящие» окна (90/180/30 дней) меняются и без новых событий; точка для графика."""
    from apps.accounts.models import DealerProfile, VerificationStatus

    from .scoring import recalculate

    n = 0
    for dealer in DealerProfile.objects.exclude(verification_status=VerificationStatus.NOT_SUBMITTED).iterator():
        recalculate(dealer)
        n += 1
    logger.info("Пересчитаны показатели дилеров: %s", n)
    return n
