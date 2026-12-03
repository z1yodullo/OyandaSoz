"""
Пересчёт показателей дилера после событий: оценка, оценка менеджера, завершение/отмена заказа, спор.

Работает и без Celery: если очередь недоступна (Redis/воркер упали) — пересчёт выполняется сразу.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import DealerAssessment, OrderReview

logger = logging.getLogger(__name__)


def enqueue_recalc(dealer_id):
    from .tasks import recalc_dealer

    try:
        recalc_dealer.delay(dealer_id)
    except Exception:  # noqa: BLE001 — брокер недоступен: считаем на месте, показатели не должны «замирать»
        logger.warning("Очередь Celery недоступна — пересчёт дилера %s выполняется сразу", dealer_id)
        recalc_dealer(dealer_id)


def schedule_recalc(dealer_id):
    transaction.on_commit(lambda: enqueue_recalc(dealer_id))


@receiver(post_save, sender=OrderReview)
@receiver(post_save, sender=DealerAssessment)
def on_score_input(sender, instance, raw=False, **kwargs):
    if not raw:
        schedule_recalc(instance.dealer_id)
