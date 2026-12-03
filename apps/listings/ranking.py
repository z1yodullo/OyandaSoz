"""
Подбор дилеров по формуле (ranking). Оценка 0–100 = Σ вес × показатель (0..1) / Σ весов.

Показатели (все 0..1):
- цена — НАША цена относительно самой дешёвой в группе «товар + марка»: 1 − 2 × (цена − мин) / мин, не ниже 0
  (на 10% дороже → 0,8; на 50% и больше → 0). Мелкая разница в цене не перечёркивает надёжность;
- надёжность — trust score / 100;
- рейтинг — байесовский рейтинг (1..5) → (R − 1) / 4; оценок нет — 0,5;
- уровень — Новичок 0, Опытный 0,5, Эксперт 1;
- объём — нужное количество: партия ≤ количество и наличие ≥ количество → 1; наличие не указано → 0,5; иначе 0.
  Без количества (каталог): наличие > 0 → 1, не указано → 0,5, ноль → 0;
- свежесть — 1 − дней с подтверждения цены / 7;
- отмены — 1 − доля заказов дилера за 180 дней, отменённых по его вине.

Веса — `RankingSettings` (суперадмин). Снабженец видит только порядок товаров (и НАШУ цену в карточках); разбивку
«почему выше» видит команда (`RankedListing.breakdown`). Цена дилера в расчёте не участвует.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import RankingSettings

PRICE_PENALTY = 2  # каждый 1% дороже самой дешёвой — минус 2% показателя цены
CANDIDATES_LIMIT = 1000  # каталог: ранжируем не больше стольких карточек за запрос
LEVELS = {"newcomer": 0.0, "experienced": 0.5, "expert": 1.0}
COMPONENTS = [
    ("price", _("цена")),
    ("trust", _("надёжность")),
    ("rating", _("рейтинг")),
    ("level", _("уровень")),
    ("volume", _("объём")),
    ("freshness", _("свежесть цены")),
    ("cancels", _("мало отмен")),
]


@dataclass
class RankedListing:
    listing: object
    score: float
    values: dict = field(default_factory=dict)  # показатель → 0..1
    points: dict = field(default_factory=dict)  # показатель → баллы в итоговой оценке

    @property
    def breakdown(self) -> list[tuple[str, int, float, float]]:
        """[(подпись, доля в оценке %, баллы, показатель 0..1)] по убыванию вклада — «цена 40%, надёжность 35%…»."""
        total = sum(self.points.values()) or 1
        rows = [(str(label), round(self.points[key] / total * 100), round(self.points[key], 1),
                 round(self.values[key], 2)) for key, label in COMPONENTS if key in self.points]
        return sorted(rows, key=lambda r: -r[2])


def _cancel_shares(dealer_ids) -> dict[int, float]:
    from apps.orders.models import CancelFault, Order, OrderStatus

    since = timezone.now() - timedelta(days=180)
    rows = (Order.objects.filter(dealer_id__in=dealer_ids, created_at__gte=since).values("dealer_id")
            .annotate(total=Count("pk"), bad=Count("pk", filter=Q(status=OrderStatus.CANCELLED,
                                                                  cancel_fault=CancelFault.DEALER))))
    return {r["dealer_id"]: r["bad"] / r["total"] for r in rows if r["total"]}


def _volume(listing, quantity) -> float:
    stock = listing.stock_quantity
    if quantity is not None:
        if listing.min_batch > quantity:
            return 0.0
        if stock is None:
            return 0.5
        return 1.0 if stock >= quantity else 0.0
    if stock is None:
        return 0.5
    return 1.0 if stock > 0 else 0.0


def rank(listings, quantity: Decimal | None = None, settings: RankingSettings | None = None) -> list[RankedListing]:
    """
    `listings` — карточки с аннотацией `client_price_value` (`for_catalog()` / `with_client_price()`).
    Возвращает их в порядке убывания оценки (при равенстве — дешевле, потом свежее).
    """
    s = settings or RankingSettings.load()
    weights = {"price": s.weight_price, "trust": s.weight_trust, "rating": s.weight_rating, "level": s.weight_level,
               "volume": s.weight_volume, "freshness": s.weight_freshness, "cancels": s.weight_cancels}
    total_weight = sum(weights.values()) or 1
    items = list(listings[:CANDIDATES_LIMIT]) if hasattr(listings, "query") else list(listings)
    if not items:
        return []
    groups = {}
    for item in items:
        groups.setdefault((item.product_id, item.grade_id), []).append(item.client_price_value)
    lows = {k: min(v) for k, v in groups.items()}
    cancels = _cancel_shares({i.dealer_id for i in items})
    now = timezone.now()
    ranked = []
    for item in items:
        low = lows[(item.product_id, item.grade_id)]
        dealer = item.dealer
        values = {
            "price": max(0.0, 1 - PRICE_PENALTY * float((item.client_price_value - low) / low)) if low else 1.0,
            "trust": min(max(dealer.trust_score / 100, 0.0), 1.0),
            "rating": float((dealer.rating_bayes - 1) / 4) if dealer.rating_bayes is not None else 0.5,
            "level": LEVELS.get(dealer.level, 0.0),
            "volume": _volume(item, quantity),
            "freshness": max(0.0, 1 - (now - item.confirmed_at).total_seconds() / 86400 / 7),
            "cancels": 1 - cancels.get(item.dealer_id, 0.0),
        }
        points = {k: weights[k] * v * 100 / total_weight for k, v in values.items() if weights[k]}
        ranked.append(RankedListing(item, round(sum(points.values()), 2), values, points))
    ranked.sort(key=lambda r: (-r.score, r.listing.client_price_value, -r.listing.confirmed_at.timestamp()))
    return ranked


def ranked_listings(listings, quantity=None) -> list:
    """Только карточки в порядке подбора (для страниц снабженца — без оценок и разбивки)."""
    return [r.listing for r in rank(listings, quantity)]
