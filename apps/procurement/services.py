"""
Бизнес-логика заявок.

Автоподбор (`match_listings`):
- только видимые в каталоге товары (дилер подтверждён, цена свежая — правило 5/7);
- тот же товар справочника; если в заявке указана марка — та же марка;
- укладывается в бюджет по НАШЕЙ цене: за единицу или за всё количество;
- минимальная партия дилера не больше нужного количества;
- район НЕ фильтрует (только информация);
- сортировка: сначала проверенные дилеры, потом дешевле, потом свежее.
"""

from django.db import IntegrityError, transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Value
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.listings.models import Listing
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import (
    BudgetType,
    Demand,
    DemandDraft,
    DemandDraftItem,
    DemandDealerNotice,
    DemandOffer,
    DemandStatus,
    OfferStatus,
    SupplierMatchNotice,
)


class DemandError(Exception):
    """Недопустимое действие с заявкой или предложением."""


MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)


def _fits_demand(qs, demand: Demand):
    """Фильтры автоподбора, общие для «товары под заявку» и «заявки под товар»."""
    qs = qs.filter(product_id=demand.product_id, min_batch__lte=demand.quantity)
    if demand.grade_id:
        qs = qs.filter(grade_id=demand.grade_id)
    if demand.budget is not None:
        if demand.budget_type == BudgetType.TOTAL:
            qs = qs.annotate(
                order_total_value=ExpressionWrapper(
                    F("client_price_value") * Value(demand.quantity, output_field=MONEY_FIELD),
                    output_field=MONEY_FIELD,
                )
            ).filter(order_total_value__lte=demand.budget)
        else:
            qs = qs.filter(client_price_value__lte=demand.budget)
    return qs


def match_listings(demand: Demand):
    """Подходящие товары по заявке (с НАШЕЙ ценой), в порядке показа."""
    return _fits_demand(Listing.objects.for_catalog(), demand).order_by(
        "-dealer__is_trusted", "client_price_value", "-dealer__trust_score", "-confirmed_at"
    )


def ranked_matches(demand: Demand):
    """Автоподбор в порядке формулы подбора (`listings.ranking`): [RankedListing] с оценкой и разбивкой."""
    from apps.listings.ranking import rank

    return rank(match_listings(demand), demand.quantity)


def ranked_offers(demand: Demand):
    from apps.listings.ranking import rank

    return rank(supplier_offers(demand), demand.quantity)


def listing_matches_demand(listing: Listing, demand: Demand) -> bool:
    qs = Listing.objects.visible().with_client_price().filter(pk=listing.pk)
    return _fits_demand(qs, demand).exists()


def supplier_offers(demand: Demand):
    """Активные предложения дилеров, которые сейчас можно заказать (товар виден в каталоге)."""
    visible = Listing.objects.for_catalog().filter(
        offers__demand=demand, offers__status=OfferStatus.ACTIVE
    )
    return visible.order_by("-dealer__is_trusted", "client_price_value", "-dealer__trust_score")


# --- Заявка снабженца --------------------------------------------------------------------


def _dealer_demand_url(demand):
    return reverse("procurement:dealer_detail", args=[demand.pk])


def _supplier_demand_url(demand):
    return reverse("procurement:detail", args=[demand.pk])


def _publish(demand: Demand) -> Demand:
    """Сохраняет открытую заявку и после коммита сообщает подходящим дилерам."""
    demand.status = DemandStatus.OPEN
    demand.save()
    from .tasks import notify_dealers_about_demand

    transaction.on_commit(lambda: notify_dealers_about_demand.delay(demand.pk))
    return demand


@transaction.atomic
def create_demand(form, supplier) -> Demand:
    demand = form.save(commit=False)
    demand.supplier = supplier
    return _publish(demand)


def notify_dealers_about_demand(demand: Demand) -> int:
    """
    Сообщает дилерам, чьи товары подходят под заявку (по одному уведомлению на дилера).
    Повторно одному дилеру о той же заявке не пишем. Возвращает число уведомлённых.
    """
    if not demand.is_open:
        return 0
    dealers = {listing.dealer for listing in match_listings(demand).select_related("dealer__user")}
    count = 0
    for dealer in dealers:
        try:
            with transaction.atomic():
                DemandDealerNotice.objects.create(demand=demand, dealer=dealer)
        except IntegrityError:
            continue  # уже сообщали
        notify(
            dealer.user,
            NotificationKind.DEMAND_MATCH,
            _("Новая заявка под ваш товар: %(title)s") % {"title": demand.title},
            _("Нужно: %(qty)s. Предложите свой товар — менеджер свяжется с вами.")
            % {"qty": f"{demand.quantity.normalize():f} {demand.product.unit.short_name}"},
            url=_dealer_demand_url(demand),
            email=True,
        )
        count += 1
    return count


def notify_about_new_listing(listing: Listing) -> dict:
    """
    Товар дилера создан или изменён: ищем открытые заявки, под которые он теперь подходит.
    Снабженцу — «новый подходящий товар», дилеру — «новая заявка под ваш товар». Без повторов.
    """
    result = {"suppliers": 0, "dealers": 0}
    listing = Listing.objects.select_related("dealer__user", "product__unit").get(pk=listing.pk)
    if not Listing.objects.visible().filter(pk=listing.pk).exists():
        return result
    demands = Demand.objects.open().filter(product_id=listing.product_id).select_related(
        "supplier__user", "product__unit", "grade"
    )
    for demand in demands:
        if not listing_matches_demand(listing, demand):
            continue
        try:
            with transaction.atomic():
                SupplierMatchNotice.objects.create(demand=demand, listing=listing)
        except IntegrityError:
            pass
        else:
            notify(
                demand.supplier.user,
                NotificationKind.DEMAND_MATCH,
                _("Новый подходящий товар по заявке «%(title)s»") % {"title": demand.title},
                url=_supplier_demand_url(demand),
            )
            result["suppliers"] += 1
        try:
            with transaction.atomic():
                DemandDealerNotice.objects.create(demand=demand, dealer=listing.dealer)
        except IntegrityError:
            continue
        notify(
            listing.dealer.user,
            NotificationKind.DEMAND_MATCH,
            _("Новая заявка под ваш товар: %(title)s") % {"title": demand.title},
            url=_dealer_demand_url(demand),
        )
        result["dealers"] += 1
    return result


@transaction.atomic
def close_demand(demand: Demand, status=DemandStatus.CLOSED) -> Demand:
    if not demand.is_open:
        raise DemandError(_("Заявка уже закрыта."))
    demand.status = status
    demand.closed_at = timezone.now()
    demand.save(update_fields=["status", "closed_at", "updated_at"])
    settle_offers(demand, ordered=status == DemandStatus.ORDERED)
    return demand


# --- Отклики дилеров ------------------------------------------------------------------------

# что пишем дилеру при смене статуса отклика
OFFER_STATUS_TEXT = {
    OfferStatus.ORDERED: _("Снабженец выбрал ваш товар и оформил заказ. Менеджер свяжется с вами."),
    OfferStatus.NOT_SELECTED: _("Снабженец оформил заказ у другого дилера."),
    OfferStatus.DEMAND_CLOSED: _("Снабженец закрыл заявку без заказа."),
}


def _panel_demand_url(demand):
    return reverse("panel:demand_detail", args=[demand.pk])


def _notify_offer_status(offer: DemandOffer):
    notify(
        offer.dealer.user,
        NotificationKind.DEMAND_OFFER,
        _("Отклик по заявке #%(id)s: %(status)s") % {"id": offer.demand_id, "status": offer.get_status_display()},
        str(OFFER_STATUS_TEXT.get(offer.status, "")),
        url=_dealer_demand_url(offer.demand),
    )


def _notify_managers_about_offer(offer: DemandOffer, edited: bool):
    """Менеджер получает уведомление о КАЖДОМ отклике (и об изменении) — с ценой дилера и нашей ценой."""
    from apps.accounts.permissions import team_with_perm
    from apps.core.templatetags.ui import money

    listing, demand = offer.listing, offer.demand
    title = (
        _("Отклик изменён по заявке #%(id)s: %(title)s") if edited else _("Новый отклик по заявке #%(id)s: %(title)s")
    ) % {"id": demand.pk, "title": listing.title}
    text = _("Дилер: %(dealer)s. Цена дилера %(dealer_price)s, наша %(our_price)s за %(unit)s.") % {
        "dealer": offer.dealer,
        "dealer_price": money(listing.price),
        "our_price": money(listing.client_price),
        "unit": listing.product.unit.short_name,
    }
    for staff in team_with_perm("panel.section_orders"):
        notify(staff, NotificationKind.DEMAND_OFFER, title, text, url=_panel_demand_url(demand))


@transaction.atomic
def make_offer(dealer, demand: Demand, listing: Listing) -> DemandOffer:
    """
    «Предложить свой товар». Один дилер — один отклик на заявку: если отклик уже есть,
    он обновляется (другой товар или повторно после отзыва), пока заявка открыта.
    """
    if not dealer.is_verified:
        raise DemandError(_("Предлагать товары можно после подтверждения документов."))
    if not demand.is_open:
        raise DemandError(_("Заявка уже закрыта."))
    if listing.dealer_id != dealer.pk:
        raise DemandError(_("Это не ваш товар."))
    if listing.product_id != demand.product_id:
        raise DemandError(_("Товар не совпадает с заявкой."))
    if not Listing.objects.visible().filter(pk=listing.pk).exists():
        raise DemandError(_("Товар не виден в каталоге: подтвердите цену или опубликуйте его."))

    offer = DemandOffer.objects.select_for_update().filter(demand=demand, dealer=dealer).first()
    edited = offer is not None
    if offer is None:
        try:
            with transaction.atomic():
                offer = DemandOffer.objects.create(demand=demand, listing=listing, dealer=dealer)
        except IntegrityError as exc:  # два нажатия одновременно
            raise DemandError(_("Отклик уже отправлен — обновите страницу.")) from exc
    else:
        if offer.status not in (OfferStatus.ACTIVE, OfferStatus.WITHDRAWN):
            raise DemandError(_("Отклик уже обработан."))
        if offer.status == OfferStatus.ACTIVE and offer.listing_id == listing.pk:
            raise DemandError(_("Этот товар уже в вашем отклике."))
        offer.listing = listing
        offer.status = OfferStatus.ACTIVE
        offer.save(update_fields=["listing", "status", "updated_at"])

    notify(
        demand.supplier.user,
        NotificationKind.DEMAND_OFFER,
        (_("Предложение по заявке «%(title)s» обновлено") if edited
         else _("Новое предложение по заявке «%(title)s»")) % {"title": demand.title},
        _("Посмотрите предложение и закажите через нас."),
        url=_supplier_demand_url(demand),
        email=not edited,
    )
    _notify_managers_about_offer(offer, edited)
    return offer


def withdraw_offer(dealer, offer: DemandOffer) -> DemandOffer:
    if offer.dealer_id != dealer.pk:
        raise DemandError(_("Это не ваш отклик."))
    if offer.status != OfferStatus.ACTIVE or not offer.demand.is_open:
        raise DemandError(_("Отклик уже неактивен."))
    offer.status = OfferStatus.WITHDRAWN
    offer.save(update_fields=["status", "updated_at"])
    return offer


def settle_offers(demand: Demand, *, ordered: bool, chosen: DemandOffer | None = None) -> int:
    """
    Заявка закрылась: отклики «Отправлен» получают итоговый статус, дилеры — уведомление.
    ordered=True (заказ по заявке): выбранный — «Выбран», остальные — «Не выбран»;
    ordered=False (снабженец закрыл): все — «Заявка закрыта». Возвращает число изменённых.
    """
    count = 0
    for offer in demand.offers.filter(status=OfferStatus.ACTIVE).select_related("dealer__user", "demand"):
        if chosen is not None and offer.pk == chosen.pk:
            offer.status = OfferStatus.ORDERED
        elif ordered:
            offer.status = OfferStatus.NOT_SELECTED
        else:
            offer.status = OfferStatus.DEMAND_CLOSED
        offer.save(update_fields=["status", "updated_at"])
        _notify_offer_status(offer)
        count += 1
    return count


def demands_for_dealer(dealer, only_mine=True):
    """Открытые заявки для дилера. По умолчанию — только по товарам, которые у него есть."""
    qs = Demand.objects.open().select_related("product__unit", "product__category", "grade", "district")
    if only_mine:
        qs = qs.filter(product__in=dealer.listings.values("product"))
    return qs.order_by("-created_at")


def reopen_after_cancel(order) -> bool:
    """
    Заказ по заявке отменён → заявка снова «Открыта» (снабженцу всё ещё нужен товар), если по ней
    нет других незакрытых заказов. Отклики «Не выбран» снова «Отправлен»; отклик отменённого заказа —
    «Отправлен», а если отменили по вине дилера — «Отозван». Снабженцу и дилерам — уведомления.
    """
    from apps.orders.models import ACTIVE_STATUSES, CancelFault, Order, OrderStatus

    demand = order.demand
    if demand is None or demand.status != DemandStatus.ORDERED:
        return False
    if Order.objects.filter(demand=demand, status__in=ACTIVE_STATUSES).exclude(pk=order.pk).exists():
        return False
    if Order.objects.filter(demand=demand, status=OrderStatus.COMPLETED).exists():
        return False
    demand.status = DemandStatus.OPEN
    demand.closed_at = None
    demand.save(update_fields=["status", "closed_at", "updated_at"])

    reactivated = []
    for offer in demand.offers.filter(status__in=[OfferStatus.ORDERED, OfferStatus.NOT_SELECTED]).select_related(
        "dealer__user"
    ):
        if offer.pk == order.offer_id and order.cancel_fault == CancelFault.DEALER:
            offer.status = OfferStatus.WITHDRAWN
        else:
            offer.status = OfferStatus.ACTIVE
            reactivated.append(offer)
        offer.save(update_fields=["status", "updated_at"])
    notify(
        demand.supplier.user,
        NotificationKind.DEMAND_OFFER,
        _("Заявка «%(title)s» снова открыта") % {"title": demand.title},
        _("Заказ %(n)s отменён. Предложения дилеров снова доступны — можно выбрать другое.") % {"n": order.number},
        url=_supplier_demand_url(demand),
    )
    for offer in reactivated:
        notify(
            offer.dealer.user,
            NotificationKind.DEMAND_OFFER,
            _("Заявка #%(id)s снова открыта — ваш отклик активен") % {"id": demand.pk},
            url=_dealer_demand_url(demand),
        )
    return True


# --- Черновик заявки (позиции из калькуляторов) ------------------------------------------------

DRAFT_LIMIT = 30  # не больше позиций в черновике


def get_draft(supplier) -> DemandDraft:
    draft, _created = DemandDraft.objects.get_or_create(supplier=supplier)
    return draft


@transaction.atomic
def add_to_draft(supplier, items) -> int:
    """
    Добавляет позиции в черновик: `items` — [(product, grade|None, quantity, source)].
    Та же позиция (товар + марка) не дублируется — количество складывается. Возвращает число добавленных.
    """
    draft = DemandDraft.objects.select_for_update().get(pk=get_draft(supplier).pk)
    added = 0
    for product, grade, quantity, source in items:
        if not product.is_active or (grade is not None and (not grade.is_active or grade.product_id != product.pk)):
            raise DemandError(_("Позиция «%(name)s» недоступна в справочнике.") % {"name": product.name})
        item = draft.items.filter(product=product, grade=grade).first()
        if item:
            item.quantity += quantity
            item.save(update_fields=["quantity"])
        else:
            if draft.items.count() >= DRAFT_LIMIT:
                raise DemandError(_("В черновике не больше %(n)s позиций.") % {"n": DRAFT_LIMIT})
            DemandDraftItem.objects.create(draft=draft, product=product, grade=grade, quantity=quantity, source=source)
        added += 1
    draft.save(update_fields=["updated_at"])
    return added


@transaction.atomic
def submit_draft(supplier, lines, *, district=None, needed_by=None, comment="") -> list[Demand]:
    """
    Отправляет черновик: каждая позиция — отдельная открытая заявка (автоподбор и отклики — по позиции).
    `lines` — [(item, quantity, budget|None)], бюджет — за всё количество. Черновик очищается.
    """
    if not lines:
        raise DemandError(_("Черновик пуст."))
    demands = []
    for item, quantity, budget in lines:
        if item.draft.supplier_id != supplier.pk:
            raise DemandError(_("Чужая позиция."))
        if not item.product.is_active or (item.grade_id and not item.grade.is_active):
            raise DemandError(_("Позиция «%(name)s» больше недоступна — удалите её.") % {"name": item.title})
        demand = Demand(
            supplier=supplier, product=item.product, grade=item.grade, quantity=quantity,
            budget_type=BudgetType.TOTAL, budget=budget, district=district, needed_by=needed_by, comment=comment,
        )
        demands.append(_publish(demand))
    DemandDraftItem.objects.filter(pk__in=[item.pk for item, *_rest in lines]).delete()
    return demands
