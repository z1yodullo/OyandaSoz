"""
Данные панели: счётчики «нужно сделать», цифры за период, график по дням, глобальный поиск.

Всё фильтруется правами сотрудника: чего нет в его разделах — того нет и в цифрах.
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import CharField, Count, DecimalField, F, Func, Q, Sum, Value
from django.db.models.functions import Coalesce, Round, TruncDate
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import DealerProfile, Role, SupplierProfile, VerificationStatus
from apps.chat.services import unread_conversations_for_team
from apps.listings.models import Listing, stale_cutoff
from apps.orders.models import CLIENT_IN_KINDS, Order, OrderStatus, Payment
from apps.procurement.models import DemandOffer, DemandStatus, OfferStatus

from .sections import can_open

ZERO = Decimal("0.00")
NEW_OFFERS_DAYS = 7


# --- Счётчики «нужно сделать сейчас» (и бейджи меню) ------------------------------------------------


def new_offers():
    """Активные предложения дилеров к открытым заявкам за последние дни."""
    since = timezone.now() - timedelta(days=NEW_OFFERS_DAYS)
    return DemandOffer.objects.filter(
        status=OfferStatus.ACTIVE, demand__status=DemandStatus.OPEN, created_at__gte=since
    )


def soon_hidden_listings():
    """Карточки на 5–7 день без подтверждения цены: ещё видны, но скоро скроются."""
    return Listing.objects.visible().filter(confirmed_at__lte=stale_cutoff())


def pending_verifications_count() -> int:
    return (
        SupplierProfile.objects.filter(verification_status=VerificationStatus.PENDING).count()
        + DealerProfile.objects.filter(verification_status=VerificationStatus.PENDING).count()
    )


COUNTERS_VERSION_KEY = "panel:counters:version"
COUNTERS_TTL = 60  # секунд; кроме того, кэш сбрасывается сразу при изменениях (panel/signals.py)


def bump_counters_version():
    """Что-то изменилось (заказ, профиль, сообщение…) — все закэшированные счётчики устарели."""
    from django.core.cache import cache

    try:
        cache.incr(COUNTERS_VERSION_KEY)
    except ValueError:
        cache.set(COUNTERS_VERSION_KEY, 2, None)
    except Exception:  # noqa: BLE001 — кэш недоступен: счётчики просто посчитаются заново
        pass


def counters(user) -> dict:
    """
    Счётчики для бейджей меню и карточек дашборда — только по доступным разделам.
    Кэш общий для сотрудников с одинаковым набором прав (до COUNTERS_TTL или до изменения данных),
    чтобы каждая страница панели не делала десяток COUNT-запросов.
    """
    from django.core.cache import cache

    from .sections import SECTIONS

    rights = [s.key for s in SECTIONS if can_open(user, s.key)] + [
        p for p in ("panel.block_users",) if user.has_perm(p)
    ]
    try:
        version = cache.get_or_set(COUNTERS_VERSION_KEY, 1, None)
        key = f"panel:counters:{version}:{','.join(rights)}"
        cached = cache.get(key)
    except Exception:  # noqa: BLE001
        key, cached = None, None
    if cached is not None:
        return cached
    data = _count(user)
    if key:
        try:
            cache.set(key, data, COUNTERS_TTL)
        except Exception:  # noqa: BLE001
            pass
    return data


def _count(user) -> dict:
    data = {}
    if can_open(user, "orders"):
        data["orders"] = Order.objects.filter(status=OrderStatus.NEW).count()
        data["offers"] = new_offers().count()
        from apps.ratings.services import orders_awaiting_assessment

        data["assess"] = orders_awaiting_assessment().count()
        from apps.claims.models import ACTIVE_STATUSES, Claim

        data["claims"] = Claim.objects.filter(status__in=ACTIVE_STATUSES).count()
    if can_open(user, "verification"):
        data["verification"] = pending_verifications_count()
    if user.has_perm("panel.block_users"):
        from apps.ratings.models import Dispute, OrderReview

        data["disputes"] = Dispute.objects.filter(status=Dispute.Status.OPEN).count()
        data["flagged"] = OrderReview.objects.filter(is_flagged=True).count()
    if can_open(user, "chats"):
        data["chats"] = unread_conversations_for_team().count()
    if can_open(user, "catalog"):
        data["stale"] = soon_hidden_listings().count()
    return data


@dataclass
class TodoCard:
    key: str
    title: str
    count: int
    hint: str
    url: str
    tone: str = "brand"  # brand | amber | green | red


def todo_cards(user, data: dict) -> list[TodoCard]:
    cards = []
    if "orders" in data:
        cards.append(TodoCard("orders", _("Новые заказы"), data["orders"],
                              _("Свяжитесь с клиентом и согласуйте условия"),
                              reverse("panel:orders") + "?status=new", "brand"))
        cards.append(TodoCard("offers", _("Новые предложения дилеров"), data["offers"],
                              _("За %(n)s дней к открытым заявкам") % {"n": NEW_OFFERS_DAYS},
                              reverse("panel:demands"), "green"))
        if data.get("assess"):
            cards.append(TodoCard("assess", _("Оцените дилеров"), data["assess"],
                                  _("Завершённые заказы без внутренней оценки дилера"),
                                  reverse("panel:orders") + "?status=completed", "amber"))
    if "verification" in data:
        cards.append(TodoCard("verification", _("Ждут проверки документов"), data["verification"],
                              _("Снабженцы и дилеры на верификации"), reverse("panel:verification"), "amber"))
    if data.get("disputes"):
        cards.append(TodoCard("disputes", _("Споры дилеров"), data["disputes"],
                              _("Дилеры оспаривают оценки или отмены"), reverse("panel:dealer_disputes"), "amber"))
    if data.get("flagged"):
        cards.append(TodoCard("flagged", _("Подозрительные оценки"), data["flagged"],
                              _("Проверьте возможную накрутку"), reverse("panel:dealer_reviews") + "?flagged=1", "red"))
    if "chats" in data:
        cards.append(TodoCard("chats", _("Непрочитанные чаты"), data["chats"],
                              _("Клиенты ждут ответа"), reverse("panel:chats"), "brand"))
    if "stale" in data:
        cards.append(TodoCard("stale", _("Карточки скоро скроются"), data["stale"],
                              _("Цена не подтверждалась 5–7 дней"),
                              reverse("panel:catalog_listings") + "?tab=soon", "red"))
    return cards


# --- Цифры за период ----------------------------------------------------------------------------

PERIODS = {
    "today": _("Сегодня"),
    "week": _("7 дней"),
    "month": _("30 дней"),
}


def period_start(period: str):
    today = timezone.localdate()
    days = {"today": 0, "week": 6, "month": 29}.get(period, 0)
    start = today - timedelta(days=days)
    return timezone.make_aware(timezone.datetime.combine(start, timezone.datetime.min.time())), start


def margin_expression():
    """Наш доход по заказу = наша цена × кол-во − цена дилера × кол-во (как Order.margin, с округлением)."""
    money = DecimalField(max_digits=14, decimal_places=2)
    return Round(F("client_price") * F("quantity"), 2, output_field=money) - Round(
        F("dealer_price") * F("quantity"), 2, output_field=money
    )


@dataclass
class PeriodStats:
    period: str
    orders_total: int | None = None
    orders_by_status: list = field(default_factory=list)
    revenue: Decimal | None = None
    cash_in: Decimal | None = None
    new_suppliers: int | None = None
    new_dealers: int | None = None


def period_stats(user, period: str) -> PeriodStats:
    since, since_date = period_start(period)
    stats = PeriodStats(period=period)
    if can_open(user, "orders"):
        orders = Order.objects.filter(created_at__gte=since)
        by_status = dict(orders.values_list("status").annotate(n=Count("pk")).values_list("status", "n"))
        stats.orders_total = sum(by_status.values())
        stats.orders_by_status = [(s, s.label, by_status.get(s.value, 0)) for s in OrderStatus]
    if user.has_perm("panel.view_revenue"):
        stats.revenue = (
            Order.objects.filter(created_at__gte=since)
            .exclude(status=OrderStatus.CANCELLED)
            .aggregate(v=Coalesce(Sum(margin_expression()), Value(ZERO)))["v"]
        )
    if can_open(user, "finance"):
        stats.cash_in = Payment.objects.filter(kind__in=CLIENT_IN_KINDS, paid_at__gte=since_date).aggregate(
            v=Coalesce(Sum("amount"), Value(ZERO))
        )["v"]
    if can_open(user, "users"):
        users = get_user_model().objects.filter(date_joined__gte=since)
        stats.new_suppliers = users.filter(role=Role.SUPPLIER).count()
        stats.new_dealers = users.filter(role=Role.DEALER).count()
    return stats


# --- График по дням -----------------------------------------------------------------------------


@dataclass
class DayPoint:
    day: object
    orders: int
    revenue: Decimal | None


def daily_series(user, days: int = 30) -> list[DayPoint]:
    if not can_open(user, "orders"):
        return []
    today = timezone.localdate()
    first = today - timedelta(days=days - 1)
    since = timezone.make_aware(timezone.datetime.combine(first, timezone.datetime.min.time()))
    rows = (
        Order.objects.filter(created_at__gte=since)
        .annotate(day=TruncDate("created_at", tzinfo=timezone.get_current_timezone()))
        .values("day")
        .annotate(
            n=Count("pk"),
            rev=Coalesce(
                Sum(margin_expression(), filter=~Q(status=OrderStatus.CANCELLED)), Value(ZERO)
            ),
        )
    )
    by_day = {r["day"]: r for r in rows}
    show_revenue = user.has_perm("panel.view_revenue")
    points = []
    for i in range(days):
        day = first + timedelta(days=i)
        row = by_day.get(day)
        points.append(
            DayPoint(
                day=day,
                orders=row["n"] if row else 0,
                revenue=(row["rev"] if row else ZERO) if show_revenue else None,
            )
        )
    return points


# --- Глобальный поиск ---------------------------------------------------------------------------

SEARCH_LIMIT = 10


class DigitsOnly(Func):
    """Только цифры строки (телефон «+992 90 123-45-67» → «992901234567»)."""

    function = "regexp_replace"
    template = "%(function)s(%(expressions)s, '[^0-9]', '', 'g')"
    output_field = CharField()


@dataclass
class SearchHit:
    title: str
    subtitle: str
    url: str


@dataclass
class SearchResults:
    query: str
    groups: list = field(default_factory=list)  # [(название группы, [SearchHit])]

    @property
    def total(self) -> int:
        return sum(len(hits) for _title, hits in self.groups)


def _order_number(query: str) -> int | None:
    """«№000123», «123», «#123» → 123."""
    m = re.fullmatch(r"\s*[№#]?\s*0*(\d{1,9})\s*", query)
    return int(m.group(1)) if m else None


def search(user, query: str) -> SearchResults:
    query = (query or "").strip()[:100]
    results = SearchResults(query=query)
    if len(query) < 2 and _order_number(query) is None:
        return results
    digits = re.sub(r"\D", "", query)

    if can_open(user, "orders"):
        q = Q(title__icontains=query) | Q(supplier__user__email__icontains=query)
        q |= Q(supplier__user__first_name__icontains=query) | Q(supplier__user__last_name__icontains=query)
        number = _order_number(query)
        if number is not None:
            q |= Q(pk=number)
        orders = Order.objects.filter(q).select_related("supplier__user").order_by("-created_at")[:SEARCH_LIMIT]
        hits = [
            SearchHit(
                f"{o.number} — {o.title}",
                f"{o.get_status_display()} · {o.supplier.user.get_full_name() or o.supplier.user.email}",
                reverse("panel:order_detail", args=[o.pk]),
            )
            for o in orders
        ]
        if hits:
            results.groups.append((_("Заказы"), hits))

    if can_open(user, "users"):
        users = get_user_model().objects.filter(is_staff=False)
        q = Q(email__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query)
        q |= Q(supplier_profile__company_name__icontains=query) | Q(dealer_profile__company_name__icontains=query)
        if len(digits) >= 4:
            users = users.annotate(phone_digits=DigitsOnly("phone"))
            q |= Q(phone_digits__contains=digits)
            q |= Q(dealer_profile__inn__startswith=digits) | Q(supplier_profile__company_inn__startswith=digits)
        found = users.filter(q).distinct().order_by("-date_joined")[:SEARCH_LIMIT]
        hits = [
            SearchHit(
                u.get_full_name() or u.email,
                f"{u.get_role_display() or _('без роли')} · {u.email}" + (f" · {u.phone}" if u.phone else ""),
                reverse("panel:user_detail", args=[u.pk]),
            )
            for u in found
        ]
        if hits:
            results.groups.append((_("Пользователи"), hits))
    return results
