"""
История цен товаров дилеров.

Запись (`record`): сигналы `listings.signals` — новый товар и любое изменение цены дилера (из кабинета, админки,
скрипта); изменение наценки категории или общей наценки — запись по каждому затронутому товару (`record_markup`).
Кто изменил — пользователь текущего запроса (`audit.services.current_request`).

Чтение:
- `client_series` — НАША цена товара по дням (снабженцу, 90 дней) — только `client_price`, без цены дилера;
- `listing_series` — цена дилера и наша по дням (сотрудникам);
- `market_series` — min/средняя/max по рынку для позиции справочника по дням (по цене дилера или нашей);
- `sharp_changes` — изменения больше ±15% за неделю.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from apps.catalog.pricing import apply_markup, markup_percent_for

from .models import Listing, PriceChange, PriceChangeReason

CENT = Decimal("0.01")
SHARP_PERCENT = Decimal("15")
SHARP_WINDOW = timedelta(days=7)


def _actor():
    from apps.audit.services import current_request

    request = current_request()
    user = getattr(request, "user", None) if request else None
    return user if user is not None and user.is_authenticated else None


def record(listing: Listing, old_price, reason: str) -> PriceChange:
    markup = markup_percent_for(listing.product.category)
    return PriceChange.objects.create(
        listing=listing, old_price=old_price, new_price=listing.price,
        client_price=apply_markup(listing.price, markup), markup_percent=markup, reason=reason,
        changed_by=_actor(),
    )


def record_markup(listings) -> int:
    """Наценка изменилась: новая НАША цена у каждого товара (цена дилера та же)."""
    rows = []
    actor = _actor()
    for listing in listings.select_related("product__category"):
        markup = markup_percent_for(listing.product.category)
        rows.append(PriceChange(listing=listing, old_price=listing.price, new_price=listing.price,
                                client_price=apply_markup(listing.price, markup), markup_percent=markup,
                                reason=PriceChangeReason.MARKUP, changed_by=actor))
    PriceChange.objects.bulk_create(rows)
    return len(rows)


# --- Ряды по дням -------------------------------------------------------------------------------------


def _day_end(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.max))


def _days(date_from: date, date_to: date) -> list[date]:
    return [date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)]


@dataclass
class Point:
    day: date
    value: Decimal | None


def _daily(changes: list[PriceChange], days: list[date], attr: str) -> list[Point]:
    """Значение на конец каждого дня = последняя запись не позже этого дня (до первой записи — None)."""
    points, i, current = [], 0, None
    for day in days:
        end = _day_end(day)
        while i < len(changes) and changes[i].changed_at <= end:
            current = getattr(changes[i], attr)
            i += 1
        points.append(Point(day, current))
    return points


def client_series(listing: Listing, days: int = 90) -> list[Point]:
    """НАША цена товара за `days` дней — для снабженца (цены дилера в результате нет)."""
    today = timezone.localdate()
    return _daily(list(listing.price_changes.order_by("changed_at", "pk")), _days(today - timedelta(days=days - 1),
                                                                                  today), "client_price")


def listing_series(listing: Listing, date_from: date, date_to: date) -> dict[str, list[Point]]:
    changes = list(listing.price_changes.order_by("changed_at", "pk"))
    days = _days(date_from, date_to)
    return {"dealer": _daily(changes, days, "new_price"), "client": _daily(changes, days, "client_price")}


@dataclass
class MarketDay:
    day: date
    low: Decimal | None
    avg: Decimal | None
    high: Decimal | None
    count: int


def market_series(product, grade, date_from: date, date_to: date, attr: str = "new_price") -> list[MarketDay]:
    """Рынок по позиции справочника: min / средняя / max цена активных товаров на конец каждого дня."""
    listings = Listing.objects.filter(product=product, is_active=True)
    if grade is not None:
        listings = listings.filter(grade=grade)
    by_listing = {}
    for change in PriceChange.objects.filter(listing__in=listings).order_by("changed_at", "pk"):
        by_listing.setdefault(change.listing_id, []).append(change)
    days = _days(date_from, date_to)
    series = [_daily(changes, days, attr) for changes in by_listing.values()]
    result = []
    for i, day in enumerate(days):
        values = [s[i].value for s in series if s[i].value is not None]
        if values:
            avg = (sum(values) / len(values)).quantize(CENT, rounding=ROUND_HALF_UP)
            result.append(MarketDay(day, min(values), avg, max(values), len(values)))
        else:
            result.append(MarketDay(day, None, None, None, 0))
    return result


@dataclass
class SharpChange:
    change: PriceChange
    before: Decimal  # цена за неделю до изменения
    percent: Decimal


def sharp_changes(since_days: int = 30, threshold: Decimal = SHARP_PERCENT) -> list[SharpChange]:
    """
    Изменения цены дилера за последние `since_days` дней, после которых цена отличается от цены неделей раньше
    больше чем на ±threshold %. Наценка не учитывается (только цена дилера).
    """
    since = timezone.now() - timedelta(days=since_days)
    recent = (PriceChange.objects.filter(changed_at__gte=since, reason=PriceChangeReason.PRICE)
              .select_related("listing__product", "listing__grade", "listing__dealer", "changed_by")
              .order_by("-changed_at"))
    result = []
    for change in recent:
        start = change.changed_at - SHARP_WINDOW
        history = PriceChange.objects.filter(listing_id=change.listing_id)
        before = (history.filter(changed_at__lte=start).order_by("-changed_at", "-pk")
                  .values_list("new_price", flat=True).first())
        if before is None:
            # товар моложе недели: база — цена до первой записи окна (или цена при создании)
            first = history.filter(changed_at__gt=start).order_by("changed_at", "pk").first()
            before = first.old_price if first and first.old_price else (first.new_price if first else None)
        if not before:
            continue
        percent = ((change.new_price - before) / before * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if abs(percent) > threshold:
            result.append(SharpChange(change, before, percent))
    return result
