"""
Счётчики панели в реальном времени: изменилось то, что считают бейджи меню, — после коммита
шлём событие в группу команды. Браузер сотрудника сам запрашивает /panel/counters/ (числа —
по ЕГО правам), поэтому в событии нет никаких данных.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models.signals import post_save

from apps.accounts.models import DealerProfile, SupplierProfile
from apps.chat.models import Conversation, Message
from apps.notifications.consumers import TEAM_COUNTERS_GROUP
from apps.orders.models import Order
from apps.procurement.models import DemandOffer

logger = logging.getLogger(__name__)



def _broadcast():
    try:
        async_to_sync(get_channel_layer().group_send)(TEAM_COUNTERS_GROUP, {"type": "panel.counters"})
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось разослать обновление счётчиков панели")


def counters_changed(*args, raw=False, **kwargs):
    if raw:
        return
    from .services import bump_counters_version

    bump_counters_version()  # закэшированные счётчики устарели
    transaction.on_commit(bump_counters_version)  # и ещё раз после коммита (на случай чтения в окне транзакции)
    transaction.on_commit(_broadcast)


from apps.listings.models import Listing  # noqa: E402
from apps.claims.models import Claim  # noqa: E402
from apps.ratings.models import DealerAssessment, Dispute, OrderReview  # noqa: E402

for _model in (Order, SupplierProfile, DealerProfile, Message, Conversation, DemandOffer, Listing,
               OrderReview, DealerAssessment, Dispute, Claim):
    post_save.connect(counters_changed, sender=_model, dispatch_uid=f"panel_counters_{_model.__name__}")
