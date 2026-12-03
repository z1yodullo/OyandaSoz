"""Бизнес-логика претензий: открыть, взять в работу, объяснение дилера, решение с деньгами."""

import io
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Min
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from PIL import Image, ImageOps, UnidentifiedImageError

from apps.accounts.permissions import team_with_perm
from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.core.masking import mask_contacts
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify
from apps.orders.models import Order, OrderStatus, OrderStatusChange, PaymentKind

from .models import (
    ACTIVE_STATUSES,
    CLAIM_DAYS,
    MAX_PHOTOS,
    Claim,
    ClaimPhoto,
    ClaimStatus,
    Culprit,
    Decision,
)

CENT = Decimal("0.01")
MAX_UPLOAD = 10 * 1024 * 1024  # 10 МБ на фото
PHOTO_SIZE = (1600, 1600)


class ClaimError(Exception):
    """Недопустимое действие с претензией (текст — пользователю)."""


def delivered_on(order):
    at = OrderStatusChange.objects.filter(order=order, to_status=OrderStatus.DELIVERED).aggregate(
        at=Min("created_at"))["at"]
    return timezone.localdate(at) if at else None


def claim_deadline(order):
    day = delivered_on(order)
    return day + timedelta(days=CLAIM_DAYS) if day else None


def why_cannot_open(user, order) -> str:
    """Причина, почему нельзя открыть претензию ("" — можно)."""
    if not (user.is_authenticated and user.is_supplier and order.supplier.user_id == user.pk):
        return _("Претензию открывает только покупатель по своему заказу.")
    if order.status not in (OrderStatus.DELIVERED, OrderStatus.COMPLETED):
        return _("Претензию можно открыть после доставки заказа.")
    deadline = claim_deadline(order)
    if deadline is None or timezone.localdate() > deadline:
        return _("Срок подачи претензии — %(n)s дней после доставки — истёк.") % {"n": CLAIM_DAYS}
    if order.claims.filter(status__in=ACTIVE_STATUSES).exists():
        return _("По заказу уже есть открытая претензия.")
    return ""


def _process_photo(upload) -> ContentFile:
    """JPEG не больше 1600 px, поворот по EXIF, БЕЗ метаданных (геолокация не утекает)."""
    if upload.size > MAX_UPLOAD:
        raise ClaimError(_("Фото больше 10 МБ."))
    try:
        with Image.open(upload) as src:
            img = ImageOps.exif_transpose(src).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ClaimError(_("Файл «%(n)s» — не изображение.") % {"n": upload.name}) from exc
    img.thumbnail(PHOTO_SIZE, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    return ContentFile(buf.getvalue(), name="photo.jpg")


def _team_recipients(order):
    return [order.manager] if order.manager_id else team_with_perm("panel.section_orders")


@transaction.atomic
def open_claim(user, order: Order, kind: str, description: str, photos=()) -> Claim:
    reason = why_cannot_open(user, order)
    if reason:
        raise ClaimError(reason)
    if len(photos) > MAX_PHOTOS:
        raise ClaimError(_("Не больше %(n)s фото.") % {"n": MAX_PHOTOS})
    text = mask_contacts(description.strip())
    if len(text) < 10:
        raise ClaimError(_("Опишите проблему подробнее (от 10 символов)."))
    processed = [_process_photo(p) for p in photos]
    try:
        with transaction.atomic():
            claim = Claim.objects.create(order=order, kind=kind, description=text)
    except IntegrityError as exc:
        raise ClaimError(_("По заказу уже есть открытая претензия.")) from exc
    for content in processed:
        photo = ClaimPhoto(claim=claim)
        photo.image.save("photo.jpg", content, save=True)
    log_action(AuditAction.CLAIM, actor=user, obj=order, event="open", claim=claim.pk, kind=kind)
    title = _("Претензия %(c)s по заказу %(n)s: %(k)s") % {"c": claim.number, "n": order.number,
                                                          "k": claim.get_kind_display()}
    for member in _team_recipients(order):
        notify(member, NotificationKind.ORDER, title, text[:300], url=reverse("panel:claim_detail", args=[claim.pk]),
               email=True)
    notify(order.dealer.user, NotificationKind.ORDER, title,
           _("Посмотрите претензию и при необходимости добавьте объяснение."),
           url=reverse("claims:dealer_detail", args=[claim.pk]), email=True)
    return claim


@transaction.atomic
def take_claim(claim: Claim, user) -> Claim:
    claim = Claim.objects.select_for_update().get(pk=claim.pk)
    if not claim.is_active:
        raise ClaimError(_("Претензия уже закрыта."))
    if claim.manager_id and claim.manager_id != user.pk and not user.is_superuser:
        raise ClaimError(_("Претензию ведёт другой менеджер."))
    claim.manager = user
    claim.status = ClaimStatus.REVIEW
    claim.save(update_fields=["manager", "status", "updated_at"])
    log_action(AuditAction.CLAIM, actor=user, obj=claim.order, event="take", claim=claim.pk)
    notify(claim.order.supplier.user, NotificationKind.ORDER,
           _("Претензия %(c)s на рассмотрении") % {"c": claim.number},
           url=reverse("claims:detail", args=[claim.pk]))
    return claim


@transaction.atomic
def add_dealer_explanation(dealer, claim: Claim, text: str) -> Claim:
    claim = Claim.objects.select_for_update().select_related("order").get(pk=claim.pk)
    if claim.order.dealer_id != dealer.pk:
        raise ClaimError(_("Это не ваша претензия."))
    if not claim.is_active:
        raise ClaimError(_("Претензия уже закрыта."))
    text = mask_contacts(text.strip())
    if len(text) < 10:
        raise ClaimError(_("Объяснение — от 10 символов."))
    claim.dealer_explanation = text
    claim.dealer_explained_at = timezone.now()
    claim.save(update_fields=["dealer_explanation", "dealer_explained_at", "updated_at"])
    for member in ([claim.manager] if claim.manager_id else _team_recipients(claim.order)):
        notify(member, NotificationKind.ORDER, _("Дилер ответил по претензии %(c)s") % {"c": claim.number},
               text[:300], url=reverse("panel:claim_detail", args=[claim.pk]))
    return claim


def _q2(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


@transaction.atomic
def resolve(claim: Claim, user, *, decision: str, culprit: str, comment: str, amount: Decimal | None = None) -> Claim:
    """
    Решение. Полный возврат — вся текущая сумма клиента; частичный — `amount` (меньше суммы клиента).
    Сумма клиента уменьшается (`client_credit`); наличными выдаётся переплата (платёж «Возврат клиенту»
    → касса `user`). Вина дилера — удержание с дилера: при полном возврате вся сумма дилеру, при частичном —
    `amount × цена дилера / наша цена`.
    """
    from apps.orders import services as orders

    claim = Claim.objects.select_for_update().get(pk=claim.pk)
    if not claim.is_active:
        raise ClaimError(_("Претензия уже закрыта."))
    if claim.manager_id and claim.manager_id != user.pk and not user.is_superuser:
        raise ClaimError(_("Решение принимает ответственный менеджер."))
    if decision not in Decision.values or culprit not in Culprit.values:
        raise ClaimError(_("Выберите решение и виновника."))
    if not comment or not comment.strip():
        raise ClaimError(_("Комментарий к решению обязателен."))
    order = Order.objects.select_for_update().get(pk=claim.order_id)

    refund = Decimal("0")
    if decision == Decision.FULL_REFUND:
        refund = order.client_total
    elif decision == Decision.PARTIAL_REFUND:
        if amount is None or amount <= 0 or amount >= order.client_total:
            raise ClaimError(_("Сумма частичного возврата — больше нуля и меньше %(t)s сом.") % {
                "t": order.client_total})
        refund = _q2(amount)

    deduction = Decimal("0")
    if refund and culprit == Culprit.DEALER:
        if decision == Decision.FULL_REFUND:
            deduction = order.dealer_total
        else:
            deduction = min(order.dealer_total, _q2(refund * order.dealer_price / order.client_price))

    if refund or deduction:
        order.client_credit += refund
        order.dealer_credit += deduction
        order.save(update_fields=["client_credit", "dealer_credit", "updated_at"])
        order.refresh_from_db()

    cash_refund = max(order.client_paid - order.client_total, Decimal("0"))
    payment = None
    if cash_refund > 0:
        payment = orders.add_payment(order, PaymentKind.REFUND, cash_refund, user,
                                     note=_("Возврат по претензии %(c)s") % {"c": claim.number})

    claim.decision, claim.culprit = decision, culprit
    claim.decision_comment = comment.strip()[:2000]
    claim.refund_amount, claim.dealer_deduction, claim.cash_refund = refund, deduction, cash_refund
    claim.refund_payment = payment
    claim.status = ClaimStatus.REJECTED if decision == Decision.REFUSAL else ClaimStatus.RESOLVED
    claim.manager = claim.manager or user
    claim.resolved_by, claim.resolved_at = user, timezone.now()
    claim.save()
    log_action(AuditAction.CLAIM, actor=user, obj=order, event="resolve", claim=claim.pk, decision=decision,
               culprit=culprit, refund=refund, cash_refund=cash_refund, dealer_deduction=deduction)

    title = _("Решение по претензии %(c)s: %(d)s") % {"c": claim.number, "d": claim.get_decision_display()}
    supplier_text = claim.decision_comment
    if cash_refund:
        supplier_text = _("Вам вернут наличными %(s)s сом. %(t)s") % {"s": cash_refund, "t": supplier_text}
    notify(order.supplier.user, NotificationKind.ORDER, title, supplier_text,
           url=reverse("claims:detail", args=[claim.pk]), email=True)
    dealer_text = claim.decision_comment
    if deduction:
        dealer_text = _("Удержано из оплаты: %(s)s сом. %(t)s") % {"s": deduction, "t": dealer_text}
    notify(order.dealer.user, NotificationKind.ORDER, title, dealer_text,
           url=reverse("claims:dealer_detail", args=[claim.pk]), email=True)
    if culprit == Culprit.DEALER:
        from apps.ratings.signals import schedule_recalc

        schedule_recalc(order.dealer_id)
    return claim
