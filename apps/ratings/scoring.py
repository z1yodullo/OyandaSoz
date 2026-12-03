"""
Расчёт рейтинга, trust score (0–100) и уровня дилера. Веса и пороги — `RatingSettings` (панель → Настройки).

Байесовский рейтинг качества: R = (C·m + Σоценок) / (C + n) — одна пятёрка не даёт 5.0.
Trust score = Σ(вес × компонент 0..1) + бонусы − min(штрафы, предел), обрезка 0..100:
  качество        (R − 1) / 4
  менеджеры       среднее сглаженных долей «вовремя» и «совпало»: (k + p·w) / (n + w)
  опыт            min(завершённых, volume_full_at) / volume_full_at
  дисциплина цен  1 − min(скрытий карточек за 90 дней / discipline_full_penalty_at, 1)
  бонусы          документы подтверждены, «Проверенный дилер»
  штрафы (180 дней) отмена по вине дилера, проблемный заказ (оценка менеджера), жалоба (качество 1–2★)
Уровень: Эксперт / Опытный / Новичок по порогам; при заморозке суперадмином — не меняется.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import (
    LEVEL_ORDER,
    DealerAssessment,
    DealerLevel,
    DealerScoreHistory,
    ListingHideEvent,
    OrderReview,
    RatingSettings,
)

D = Decimal
TWO = D("0.01")


def bayes_rating(total: D, count: int, prior: D, weight: int) -> D:
    return ((D(weight) * prior + D(total)) / (D(weight) + D(count))).quantize(TWO, rounding=ROUND_HALF_UP)


def smoothed_share(hits: int, count: int, prior: D, weight: int) -> D:
    return (D(hits) + prior * D(weight)) / (D(count) + D(weight))


@dataclass
class ScoreBreakdown:
    rating_avg: D | None
    rating_count: int
    rating_bayes: D
    completed_orders: int
    hides_90d: int
    components: dict = field(default_factory=dict)  # подпись → баллы
    penalties: dict = field(default_factory=dict)  # подпись → баллы (положительные)
    problems_recent: int = 0  # проблемных заказов за expert_no_problems_days
    trust_score: int = 0
    level: str = DealerLevel.NEWCOMER


def compute(dealer, s: RatingSettings | None = None, now=None) -> ScoreBreakdown:
    """Считает показатели дилера (ничего не сохраняет)."""
    from apps.orders.models import CancelFault, Order, OrderStatus

    s = s or RatingSettings.load()
    now = now or timezone.now()

    reviews = OrderReview.objects.filter(dealer=dealer, excluded=False)
    agg = reviews.aggregate(n=Count("pk"), total=Sum("quality"))
    n, total = agg["n"] or 0, agg["total"] or 0
    avg = (D(total) / D(n)).quantize(TWO, rounding=ROUND_HALF_UP) if n else None
    bayes = bayes_rating(D(total), n, s.prior_rating, s.prior_weight)

    assessments = DealerAssessment.objects.filter(dealer=dealer)
    a = assessments.aggregate(n=Count("pk"), on_time=Count("pk", filter=Q(on_time=True)),
                              matched=Count("pk", filter=Q(matched=True)))
    manager_share = (
        smoothed_share(a["on_time"], a["n"], s.prior_manager_share, s.prior_manager_weight)
        + smoothed_share(a["matched"], a["n"], s.prior_manager_share, s.prior_manager_weight)
    ) / 2

    completed = Order.objects.filter(dealer=dealer, status=OrderStatus.COMPLETED).count()
    hides = ListingHideEvent.objects.filter(dealer=dealer, created_at__gte=now - timedelta(days=90)).count()

    volume = min(D(completed), D(s.volume_full_at)) / D(max(s.volume_full_at, 1))
    discipline = 1 - min(D(hides) / D(max(s.discipline_full_penalty_at, 1)), D(1))
    components = {
        _("Качество товара"): s.weight_quality * (bayes - 1) / 4,
        _("Оценки менеджеров"): s.weight_manager * manager_share,
        _("Опыт"): s.weight_volume * volume,
        _("Дисциплина цен"): s.weight_discipline * discipline,
    }
    if dealer.is_verified:
        components[_("Документы подтверждены")] = s.bonus_verified
    if dealer.is_trusted:
        components[_("«Проверенный дилер»")] = s.bonus_trusted

    since = now - timedelta(days=180)
    dealer_cancels = Order.objects.filter(
        dealer=dealer, status=OrderStatus.CANCELLED, cancel_fault=CancelFault.DEALER, updated_at__gte=since
    ).count()
    problems = assessments.filter(problematic=True, created_at__gte=since).count()
    complaints = reviews.filter(quality__lte=2, created_at__gte=since).count()
    from apps.claims.models import Claim, ClaimStatus, Culprit

    claims = Claim.objects.filter(order__dealer=dealer, culprit=Culprit.DEALER, status=ClaimStatus.RESOLVED,
                                  resolved_at__gte=since).count()
    penalties = {}
    if dealer_cancels:
        penalties[_("Отмены по вине дилера: %(n)s") % {"n": dealer_cancels}] = s.penalty_dealer_cancel * dealer_cancels
    if problems:
        penalties[_("Проблемные заказы: %(n)s") % {"n": problems}] = s.penalty_problem * problems
    if complaints:
        penalties[_("Жалобы (качество 1–2★): %(n)s") % {"n": complaints}] = s.penalty_complaint * complaints
    if claims:
        penalties[_("Претензии по вине дилера: %(n)s") % {"n": claims}] = s.penalty_claim * claims

    raw = sum(components.values(), D(0)) - min(sum(penalties.values(), D(0)), s.penalty_cap)
    trust = int(max(D(0), min(D(100), raw)).quantize(D("1"), rounding=ROUND_HALF_UP))

    b = ScoreBreakdown(
        rating_avg=avg, rating_count=n, rating_bayes=bayes, completed_orders=completed, hides_90d=hides,
        components={k: v.quantize(D("0.1"), rounding=ROUND_HALF_UP) for k, v in components.items()},
        penalties={k: v.quantize(D("0.1"), rounding=ROUND_HALF_UP) for k, v in penalties.items()},
        problems_recent=assessments.filter(
            problematic=True, created_at__gte=now - timedelta(days=s.expert_no_problems_days)
        ).count(),
        trust_score=trust,
    )
    b.level = level_for(dealer, b, s)
    return b


def _meets(level, dealer, b: ScoreBreakdown, s: RatingSettings, margin: bool) -> bool:
    """Проходит ли дилер пороги уровня. margin=True — с запасом (для удержания уже достигнутого уровня)."""
    m_trust = s.down_margin_trust if margin else 0
    m_rating = s.down_margin_rating if margin else D(0)
    if level == DealerLevel.EXPERT:
        return (b.completed_orders >= s.expert_orders and b.rating_bayes >= s.expert_rating - m_rating
                and b.trust_score >= s.expert_trust - m_trust and dealer.is_trusted and b.problems_recent == 0)
    if level == DealerLevel.EXPERIENCED:
        return (b.completed_orders >= s.mid_orders and b.rating_bayes >= s.mid_rating - m_rating
                and b.trust_score >= s.mid_trust - m_trust)
    return True


def level_for(dealer, b: ScoreBreakdown, s: RatingSettings) -> str:
    """
    Уровень с гистерезисом: повышение — по полным порогам, понижение — только если показатели упали ниже
    «порог − запас» (жёсткие условия — число заказов, значок, проблемные заказы — без запаса).
    Так уровень не «мигает» и дилер не получает уведомления «повышен/понижен» после каждого пересчёта.
    """
    if not dealer.is_verified:
        return DealerLevel.NEWCOMER
    strict = next(lvl for lvl in reversed(LEVEL_ORDER) if _meets(lvl, dealer, b, s, margin=False))
    current = dealer.level if dealer.level in LEVEL_ORDER else DealerLevel.NEWCOMER
    if LEVEL_ORDER.index(strict) >= LEVEL_ORDER.index(current):
        return strict  # повышение или без изменений
    # понижение: удерживаем самый высокий уровень (не выше текущего), который проходит с запасом
    for lvl in reversed(LEVEL_ORDER[: LEVEL_ORDER.index(current) + 1]):
        if _meets(lvl, dealer, b, s, margin=True):
            return lvl
    return DealerLevel.NEWCOMER


@transaction.atomic
def recalculate(dealer, now=None) -> ScoreBreakdown:
    """Пересчитывает и сохраняет показатели, точку истории за сегодня; при смене уровня — уведомление дилеру."""
    from apps.accounts.models import DealerProfile
    from apps.notifications.models import NotificationKind
    from apps.notifications.services import notify

    now = now or timezone.now()
    dealer = DealerProfile.objects.select_for_update().get(pk=dealer.pk)
    b = compute(dealer, now=now)
    old_level = dealer.level
    new_level = old_level if dealer.level_frozen else b.level

    dealer.trust_score = b.trust_score
    dealer.rating_avg = b.rating_avg
    dealer.rating_count = b.rating_count
    dealer.rating_bayes = b.rating_bayes
    dealer.completed_orders = b.completed_orders
    dealer.score_updated_at = now
    fields = ["trust_score", "rating_avg", "rating_count", "rating_bayes", "completed_orders", "score_updated_at"]
    if new_level != old_level:
        dealer.level = new_level
        dealer.level_changed_at = now
        fields += ["level", "level_changed_at"]
    dealer.save(update_fields=fields)
    DealerScoreHistory.objects.update_or_create(
        dealer=dealer, date=timezone.localdate(now),
        defaults={"trust_score": b.trust_score, "level": dealer.level, "rating": b.rating_bayes},
    )

    if new_level != old_level:
        up = LEVEL_ORDER.index(new_level) > LEVEL_ORDER.index(old_level)
        label = DealerLevel(new_level).label
        notify(
            dealer.user,
            NotificationKind.SYSTEM,
            (_("Поздравляем! Ваш уровень: «%(level)s»") if up else _("Ваш уровень понижен до «%(level)s»"))
            % {"level": label},
            _("Подробности и что улучшить — на странице «Мой уровень»."),
            url=reverse("ratings:dealer_level"),
            email=True,
        )
    return b


def next_level_hints(dealer, b: ScoreBreakdown, s: RatingSettings | None = None) -> tuple[str | None, list, int]:
    """
    Следующий уровень, понятные подсказки «что улучшить» и прогресс 0–100 до него.
    Прогресс — среднее выполнения порогов (заказы, рейтинг, trust score).
    """
    s = s or RatingSettings.load()
    current = LEVEL_ORDER.index(dealer.level) if dealer.level in LEVEL_ORDER else 0
    hints = []
    if b.hides_90d:
        hints.append(_("Обновляйте цены вовремя — %(n)s карточек скрылись за 90 дней (нажимайте «Всё актуально»).")
                     % {"n": b.hides_90d})
    if current >= len(LEVEL_ORDER) - 1:
        return None, hints, 100
    target = LEVEL_ORDER[current + 1]
    if target == DealerLevel.EXPERIENCED:
        need_orders, need_rating, need_trust = s.mid_orders, s.mid_rating, s.mid_trust
    else:
        need_orders, need_rating, need_trust = s.expert_orders, s.expert_rating, s.expert_trust
    label = DealerLevel(target).label
    if b.completed_orders < need_orders:
        hints.insert(0, _("Осталось %(n)s завершённых заказов до уровня «%(level)s».")
                     % {"n": need_orders - b.completed_orders, "level": label})
    if b.rating_bayes < need_rating:
        hints.append(_("Нужен рейтинг от %(r)s (сейчас %(cur)s): следите за соответствием сорта и марки описанию.")
                     % {"r": need_rating, "cur": b.rating_bayes})
    if b.trust_score < need_trust:
        hints.append(_("Нужен trust score от %(t)s (сейчас %(cur)s).") % {"t": need_trust, "cur": b.trust_score})
    if target == DealerLevel.EXPERT:
        if not dealer.is_trusted:
            hints.append(_("Для «Эксперта» нужен значок «Проверенный дилер» — попросите менеджера о выезде на склад."))
        if b.problems_recent:
            hints.append(_("Для «Эксперта» нужно %(d)s дней без проблемных заказов.") % {"d": s.expert_no_problems_days})
    parts = [
        min(D(b.completed_orders) / D(max(need_orders, 1)), D(1)),
        min(b.rating_bayes / need_rating, D(1)) if need_rating else D(1),
        min(D(b.trust_score) / D(max(need_trust, 1)), D(1)),
    ]
    progress = int((sum(parts) / len(parts) * 100).quantize(D("1")))
    return target, hints, progress


STALE_AFTER = timedelta(hours=26)


def ensure_fresh(dealer):
    """
    Показатели старше суток (ежедневный пересчёт не прошёл — например, Celery Beat стоит) —
    пересчитываем прямо при открытии страницы. Возвращает свежий профиль.
    """
    if dealer.score_updated_at is None or timezone.now() - dealer.score_updated_at > STALE_AFTER:
        recalculate(dealer)
        dealer.refresh_from_db()
    return dealer
