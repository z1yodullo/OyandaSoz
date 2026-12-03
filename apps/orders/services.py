"""
Бизнес-логика заказов.

- `create_order` — «Заказать через нас» (из каталога или из заявки/предложения);
  `create_phone_order` — заказ по телефону, оформляет менеджер в админке.
- `recalculate_prices` — менеджер изменил наценку или нашу цену: второе пересчитывается.
- `change_status` — переходы по TRANSITIONS с проверками оплаты и записью в историю.
- `validate_payment` / `add_payment` — платежи наличными; предоплата, покрывшая нужную сумму,
  сама переводит согласованный заказ в «Предоплата получена».
"""

from decimal import Decimal

from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.permissions import can_place_order
from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.catalog.pricing import apply_markup, markup_percent_for
from apps.core.models import PlatformSettings
from apps.listings.models import Listing
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify, notify_team
from apps.procurement.models import DemandOffer, DemandStatus, OfferStatus

from .models import (
    CLIENT_IN_KINDS,
    CancelFault,
    Order,
    OrderSource,
    OrderStatus,
    OrderStatusChange,
    Payment,
    PaymentKind,
    q2,
)


class OrderError(Exception):
    """Недопустимое действие с заказом."""


def _supplier_url(order):
    return reverse("orders:detail", args=[order.pk])


def _dealer_url(order):
    return reverse("orders:dealer_detail", args=[order.pk])


def _admin_url(order):
    """Ссылка для команды — карточка заказа в панели управления."""
    return reverse("panel:order_detail", args=[order.pk])


def _log(order, from_status, to_status, user, comment=""):
    return OrderStatusChange.objects.create(
        order=order, from_status=from_status, to_status=to_status, changed_by=user, comment=comment[:500]
    )


# --- Оформление ------------------------------------------------------------------------


def validate_quantity(listing: Listing, quantity: Decimal):
    if quantity < listing.min_batch:
        raise OrderError(
            _("Минимальная партия — %(n)s %(unit)s.")
            % {"n": f"{listing.min_batch.normalize():f}", "unit": listing.product.unit.short_name}
        )
    if listing.stock_quantity is not None and quantity > listing.stock_quantity:
        raise OrderError(
            _("В наличии только %(n)s %(unit)s.")
            % {"n": f"{listing.stock_quantity.normalize():f}", "unit": listing.product.unit.short_name}
        )


@transaction.atomic
def create_order(user, listing: Listing, *, quantity, delivery_address, desired_date=None, comment="", demand=None) -> Order:
    """«Заказать через нас» на сайте — оформляет сам верифицированный снабженец."""
    if not can_place_order(user):
        raise OrderError(_("Оформить заказ можно после верификации."))
    return _create_order(
        user.supplier_profile, listing, actor=user, source=OrderSource.SITE, quantity=quantity,
        delivery_address=delivery_address, desired_date=desired_date, comment=comment, demand=demand,
    )


@transaction.atomic
def create_phone_order(manager, supplier, listing: Listing, *, quantity, delivery_address, desired_date=None,
                       comment="", demand=None) -> Order:
    """
    Заказ по телефону: менеджер оформляет его за снабженца в админке.
    Правила те же, что на сайте: снабженец верифицирован, товар виден в каталоге, партия/наличие.
    Менеджер сразу становится ответственным за заказ.
    """
    if not supplier.is_verified:
        raise OrderError(_("Снабженец не прошёл верификацию — заказ оформить нельзя."))
    order = _create_order(
        supplier, listing, actor=manager, source=OrderSource.PHONE, quantity=quantity,
        delivery_address=delivery_address, desired_date=desired_date, comment=comment, demand=demand,
    )
    order.manager = manager
    order.save(update_fields=["manager", "updated_at"])
    log_action(AuditAction.ORDER_CREATED, actor=manager, obj=order, client_total=order.client_total)
    notify(
        supplier.user,
        NotificationKind.ORDER,
        _("Оформлен заказ %(number)s: %(title)s") % {"number": order.number, "title": order.title},
        _("Менеджер оформил заказ по вашему звонку. Проверьте детали."),
        url=_supplier_url(order),
        email=True,
    )
    return order


def _create_order(supplier, listing, *, actor, source, quantity, delivery_address, desired_date, comment, demand):
    if not Listing.objects.visible().filter(pk=listing.pk).exists():
        raise OrderError(_("Товар сейчас недоступен для заказа."))
    validate_quantity(listing, quantity)

    offer = None
    if demand is not None:
        if demand.supplier_id != supplier.pk:
            raise OrderError(_("Это не ваша заявка."))
        if not demand.is_open:
            raise OrderError(_("Заявка уже закрыта."))
        offer = DemandOffer.objects.filter(demand=demand, listing=listing, status=OfferStatus.ACTIVE).first()

    # снимок цен: наценка категории (или общая) → наша цена; как в каталоге
    markup = markup_percent_for(listing.product.category)
    order = Order.objects.create(
        supplier=supplier,
        dealer=listing.dealer,
        listing=listing,
        demand=demand,
        offer=offer,
        product=listing.product,
        grade=listing.grade,
        title=listing.title,
        unit_name=listing.product.unit.short_name,
        quantity=quantity,
        dealer_price=listing.price,
        markup_percent=markup,
        client_price=apply_markup(listing.price, markup),
        prepayment_percent=PlatformSettings.load().default_prepayment_percent,
        delivery_address=delivery_address,
        desired_date=desired_date,
        client_comment=comment,
        source=source,
    )
    log_comment = str(_("Заказ по телефону")) if source == OrderSource.PHONE else ""
    _log(order, "", OrderStatus.NEW, actor, log_comment)

    if demand is not None:
        demand.status = DemandStatus.ORDERED
        demand.closed_at = timezone.now()
        demand.save(update_fields=["status", "closed_at", "updated_at"])
        # выбранный отклик — «Выбран», остальные — «Не выбран»; дилеры получают уведомление
        from apps.procurement.services import settle_offers

        settle_offers(demand, ordered=True, chosen=offer)

    notify_team(
        NotificationKind.ORDER,
        _("Новый заказ %(number)s: %(title)s") % {"number": order.number, "title": order.title},
        _("Количество: %(qty)s %(unit)s") % {"qty": f"{quantity.normalize():f}", "unit": order.unit_name},
        url=_admin_url(order),
        email=True,
    )
    notify(
        order.dealer.user,
        NotificationKind.ORDER,
        _("Новый заказ на ваш товар: %(title)s") % {"title": order.title},
        _("Менеджер свяжется с вами, чтобы согласовать заказ."),
        url=_dealer_url(order),
        email=True,
    )
    return order


# --- Цены (менеджер) ---------------------------------------------------------------------


def recalculate_prices(order: Order, changed: set) -> None:
    """
    Менеджер изменил наценку → пересчитываем нашу цену; изменил нашу цену → пересчитываем наценку.
    Объект только меняется, сохранение — у вызывающего кода.
    """
    if "client_price" in changed and order.client_price is not None:
        if order.dealer_price:
            order.markup_percent = q2((order.client_price / order.dealer_price - 1) * 100)
    elif "markup_percent" in changed and order.markup_percent is not None:
        order.client_price = apply_markup(order.dealer_price, order.markup_percent)


@transaction.atomic
def take_order(order: Order, user) -> Order:
    """«Взять в работу»: сотрудник становится ответственным менеджером заказа."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED):
        raise OrderError(_("Заказ уже закрыт."))
    if order.manager_id == user.pk:
        return order
    if order.manager_id and not user.is_superuser:
        raise OrderError(_("У заказа уже есть ответственный: %(name)s.") % {"name": order.manager})
    previous = str(order.manager) if order.manager_id else ""
    order.manager = user
    order.save(update_fields=["manager", "updated_at"])
    log_action(AuditAction.ORDER_ASSIGNED, actor=user, obj=order, manager=user.email, previous=previous)
    return order


TERMS_FIELDS = ("quantity", "markup_percent", "client_price", "delivery_cost", "prepayment_percent")


@transaction.atomic
def update_terms(order: Order, user, *, manager_note=None, **values) -> Order:
    """
    Менеджер меняет условия: количество, наценку ИЛИ нашу цену (второе пересчитывается), доставку,
    % предоплаты — только пока заказ «Новый»/«Согласован». Заметку для команды — всегда.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    changed = {k for k, v in values.items() if k in TERMS_FIELDS and v is not None and getattr(order, k) != v}
    if changed and not order.prices_editable:
        raise OrderError(_("Условия можно менять, пока заказ «Новый» или «Согласован»."))
    before = {k: getattr(order, k) for k in TERMS_FIELDS}
    for name in changed:
        setattr(order, name, values[name])
    if "client_price" in changed and "markup_percent" in changed:
        changed.discard("markup_percent")  # обе изменены — главнее наша цена
    recalculate_prices(order, changed)
    if order.client_price is None or order.client_price <= 0:
        raise OrderError(_("Наша цена должна быть больше нуля."))
    fields = ["updated_at"]
    diff = {}
    for name in TERMS_FIELDS:
        if getattr(order, name) != before[name]:
            fields.append(name)
            diff[name] = {"было": before[name], "стало": getattr(order, name)}
    if manager_note is not None and manager_note != order.manager_note:
        order.manager_note = manager_note
        fields.append("manager_note")
    if len(fields) > 1:
        order.save(update_fields=fields)
        if diff:
            log_action(AuditAction.ORDER_EDITED, actor=user, obj=order, **diff)
    return order


# --- Статусы -----------------------------------------------------------------------------


STATUS_TEXT_FOR_CLIENT = {
    OrderStatus.CONFIRMED: _("Заказ согласован. Внесите предоплату — сумма указана в заказе."),
    OrderStatus.PREPAID: _("Предоплата получена. Готовим доставку."),
    OrderStatus.DELIVERING: _("Заказ в пути."),
    OrderStatus.DELIVERED: _("Заказ доставлен. Оплатите остаток."),
    OrderStatus.COMPLETED: _("Заказ завершён. Спасибо!"),
    OrderStatus.CANCELLED: _("Заказ отменён."),
}


@transaction.atomic
def change_status(order: Order, new_status: str, user, comment: str = "", cancel_fault: str = "") -> Order:
    order = Order.objects.select_for_update().get(pk=order.pk)
    old = order.status
    if new_status not in order.allowed_transitions():
        raise OrderError(
            _("Нельзя перейти из «%(old)s» в «%(new)s».")
            % {"old": order.get_status_display(), "new": OrderStatus(new_status).label}
        )
    if new_status == OrderStatus.PREPAID and order.prepayment_due > 0:
        raise OrderError(_("Предоплата ещё не получена полностью: не хватает %(sum)s сом.") % {"sum": order.prepayment_due})
    if new_status == OrderStatus.COMPLETED and order.client_due > 0:
        raise OrderError(_("Клиент ещё не оплатил остаток: %(sum)s сом.") % {"sum": order.client_due})
    if new_status == OrderStatus.CANCELLED and not comment.strip():
        raise OrderError(_("Укажите причину отмены."))

    order.status = new_status
    if order.manager_id is None and user is not None and user.is_staff:
        order.manager = user  # первый, кто взял заказ в работу
    fields = ["status", "manager", "updated_at"]
    if new_status == OrderStatus.CANCELLED:
        # чья вина: клиент отменил сам — клиент; иначе выбирает менеджер (по умолчанию «другое»)
        if cancel_fault not in CancelFault.values:
            is_client = user is not None and not user.is_staff and order.supplier.user_id == user.pk
            cancel_fault = CancelFault.CLIENT if is_client else CancelFault.OTHER
        order.cancel_fault = cancel_fault
        fields.append("cancel_fault")
    if new_status == OrderStatus.COMPLETED:
        order.completed_at = timezone.now()
        fields.append("completed_at")
    order.save(update_fields=fields)
    _log(order, old, new_status, user, comment)
    log_action(
        AuditAction.ORDER_STATUS, actor=user, obj=order,
        old=OrderStatus(old).label, new=OrderStatus(new_status).label, comment=comment,
    )

    text = str(STATUS_TEXT_FOR_CLIENT.get(new_status, ""))
    if new_status == OrderStatus.CANCELLED and comment:
        text = f"{text} {_('Причина')}: {comment}"
    notify(
        order.supplier.user,
        NotificationKind.ORDER,
        _("Заказ %(number)s: %(status)s") % {"number": order.number, "status": order.get_status_display()},
        text,
        url=_supplier_url(order),
        email=True,
    )
    if new_status == OrderStatus.CANCELLED and order.demand_id:
        # заказ по заявке отменён — заявка снова открыта, отклики снова активны
        from apps.procurement.services import reopen_after_cancel

        reopen_after_cancel(order)
    if new_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED):
        # рейтинг дилера: завершённый заказ (опыт) или отмена (штраф, если по вине дилера)
        from apps.ratings.signals import schedule_recalc

        schedule_recalc(order.dealer_id)
    if new_status == OrderStatus.COMPLETED:
        from apps.ratings.services import request_review

        transaction.on_commit(lambda: request_review(order))
    if new_status in (OrderStatus.CONFIRMED, OrderStatus.CANCELLED, OrderStatus.DELIVERING):
        notify(
            order.dealer.user,
            NotificationKind.ORDER,
            _("Заказ %(number)s: %(status)s") % {"number": order.number, "status": order.get_status_display()},
            url=_dealer_url(order),
        )
    return order


@transaction.atomic
def cancel_by_supplier(order: Order, user) -> Order:
    """Снабженец может сам отменить заказ, пока менеджер его не согласовал."""
    if order.supplier.user_id != user.pk:
        raise OrderError(_("Это не ваш заказ."))
    if order.status != OrderStatus.NEW:
        raise OrderError(_("Заказ уже согласован — для отмены напишите менеджеру."))
    order = change_status(order, OrderStatus.CANCELLED, user, comment=str(_("Отменён клиентом")))
    notify_team(
        NotificationKind.ORDER,
        _("Клиент отменил заказ %(number)s") % {"number": order.number},
        url=_admin_url(order),
    )
    return order


# --- Платежи -----------------------------------------------------------------------------


def validate_payment(order: Order, kind: str, amount: Decimal, pending=()) -> None:
    """
    Проверка нового платежа. `pending` — ещё не сохранённые платежи из той же формы
    (список пар kind, amount), чтобы несколько строк сразу не дали переплату.
    """
    if amount is None or amount <= 0:
        raise OrderError(_("Сумма должна быть больше нуля."))
    client_in = order.client_received + sum((a for k, a in pending if k in CLIENT_IN_KINDS), Decimal(0))
    refunded = order.refunded + sum((a for k, a in pending if k == PaymentKind.REFUND), Decimal(0))
    dealer_paid = order.dealer_paid + sum((a for k, a in pending if k == PaymentKind.DEALER), Decimal(0))

    if order.status == OrderStatus.CANCELLED and kind != PaymentKind.REFUND:
        raise OrderError(_("Заказ отменён: можно записать только возврат клиенту."))
    if kind in CLIENT_IN_KINDS and client_in - refunded + amount > order.client_total:
        raise OrderError(
            _("Переплата: клиент должен ещё %(due)s сом.") % {"due": max(order.client_total - client_in + refunded, 0)}
        )
    if kind == PaymentKind.REFUND and amount > client_in - refunded:
        raise OrderError(_("Возврат больше, чем получено от клиента."))
    if kind == PaymentKind.DEALER and dealer_paid + amount > order.dealer_total:
        raise OrderError(
            _("Переплата дилеру: осталось %(due)s сом.") % {"due": max(order.dealer_total - dealer_paid, 0)}
        )


@transaction.atomic
def add_payment(order: Order, kind: str, amount: Decimal, user, paid_at=None, note="", receipt_no="",
                idempotency_key=None) -> Payment:
    """
    Платёж наличными + запись в кассе сотрудника `user` (`finance.services.record_payment`).
    Повтор той же формы (тот же `idempotency_key`) возвращает уже созданный платёж.
    """
    from apps.finance.services import record_payment

    if idempotency_key and (existing := Payment.objects.filter(idempotency_key=idempotency_key).first()):
        return existing
    order = Order.objects.select_for_update().get(pk=order.pk)
    validate_payment(order, kind, amount)
    payment = Payment.objects.create(
        order=order, kind=kind, amount=amount, paid_at=paid_at or timezone.localdate(), note=note, created_by=user,
        idempotency_key=idempotency_key or None,
    )
    record_payment(payment, user, receipt_no=receipt_no)
    order.refresh_payments()
    log_action(
        AuditAction.PAYMENT, actor=user, obj=order,
        kind=payment.get_kind_display(), amount=amount, paid_at=payment.paid_at, note=note,
    )

    if kind in CLIENT_IN_KINDS:
        notify(
            order.supplier.user,
            NotificationKind.ORDER,
            _("Заказ %(number)s: получена оплата %(sum)s сом.") % {"number": order.number, "sum": amount},
            _("Осталось оплатить: %(due)s сом.") % {"due": order.client_due},
            url=_supplier_url(order),
        )
        # предоплата покрыта — согласованный заказ сам переходит дальше
        if order.status == OrderStatus.CONFIRMED and order.prepayment_due == 0:
            change_status(order, OrderStatus.PREPAID, user, comment=str(_("Автоматически: предоплата получена")))
    elif kind == PaymentKind.DEALER:
        notify(
            order.dealer.user,
            NotificationKind.ORDER,
            _("Заказ %(number)s: вам выплачено %(sum)s сом.") % {"number": order.number, "sum": amount},
            url=_dealer_url(order),
        )
    return payment


@transaction.atomic
def reverse_payment(payment: Payment, user, reason: str) -> Payment:
    """
    Сторно ошибочного платежа: платёж того же типа с обратной суммой (`reverses`) + сторно записи кассы
    в той же кассе. Статус заказа не меняется — менеджер решает сам. Повторное сторно запрещено.
    """
    from apps.finance.services import record_payment

    payment = Payment.objects.select_for_update().select_related("order").get(pk=payment.pk)
    if not reason or not reason.strip():
        raise OrderError(_("Укажите причину сторно."))
    if payment.is_reversal or Payment.objects.filter(reverses=payment).exists():
        raise OrderError(_("Этот платёж уже сторнирован или сам является сторно."))
    # сторно меняет кассу того, кто принял деньги: свой платёж — сам, чужой — только видящий все кассы
    if payment.created_by_id != user.pk and not user.has_perm("panel.view_all_cash"):
        raise OrderError(_("Сторнировать можно только свой платёж. Чужой — суперадмин."))
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    reversal = Payment.objects.create(
        order=order, kind=payment.kind, amount=-payment.amount, paid_at=timezone.localdate(),
        note=str(_("Сторно платежа от %(d)s: %(r)s") % {"d": payment.paid_at.strftime("%d.%m.%Y"),
                                                      "r": reason.strip()})[:300],
        created_by=user, reverses=payment,
    )
    record_payment(reversal, user)
    order.refresh_payments()
    log_action(AuditAction.PAYMENT_REVERSAL, actor=user, obj=order, kind=payment.get_kind_display(),
               amount=payment.amount, reason=reason)
    return reversal
