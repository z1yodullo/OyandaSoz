"""
Оценки заказов, внутренние оценки менеджеров, модерация, ручное управление уровнем.

Правила:
- оценить можно только СВОЙ заказ в статусе «Завершён», один раз, в течение REVIEW_DAYS дней;
- при 1–2★ комментарий обязателен, менеджер заказа (или все с разделом «Заказы») получает уведомление;
- комментарий маскируется (телефоны, email, ники — как в чате);
- нельзя оценить, если снабженец и дилер — один человек (телефон, ИНН, ФИО по паспорту);
- много пятёрок от одного снабженца одному дилеру — флаг модераторам.
"""

import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.permissions import team_with_perm
from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.core.masking import mask_contacts
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import LEVEL_ORDER, DealerAssessment, DealerLevel, OrderReview

REVIEW_DAYS = 14
COMMENT_MAX = 500
SUSPICIOUS_FIVES = 3  # столько пятёрок от одного снабженца одному дилеру…
SUSPICIOUS_DAYS = 30  # …за столько дней — флаг модератору


class RatingError(Exception):
    """Недопустимое действие с оценкой."""


def _digits(value) -> str:
    return re.sub(r"\D", "", value or "")


def _name_words(value) -> frozenset:
    return frozenset(w for w in re.split(r"\s+", (value or "").lower().replace("ё", "е")) if len(w) > 1)


def same_person(supplier, dealer) -> str:
    """Признак, что снабженец и дилер — один человек ('' — не похоже). Тогда оценка не принимается."""
    su, du = supplier.user, dealer.user
    if su.pk == du.pk:
        return _("один аккаунт")
    phone = _digits(su.phone)
    if len(phone) >= 9 and phone == _digits(du.phone):
        return _("совпадает телефон")
    if supplier.company_inn and supplier.company_inn == dealer.inn:
        return _("совпадает ИНН")
    passport_name = _name_words(supplier.passport_full_name)
    dealer_name = _name_words(du.get_full_name())
    if len(passport_name) >= 2 and passport_name == dealer_name:
        return _("совпадает ФИО")
    return ""


PUBLIC_EMAIL_DOMAINS = {
    "gmail.com", "mail.ru", "yandex.ru", "ya.ru", "inbox.ru", "list.ru", "bk.ru", "outlook.com", "hotmail.com",
    "yahoo.com", "icloud.com", "rambler.ru", "proton.me", "protonmail.com", "example.com",
}
SHARED_IP_DAYS = 90


def _norm_address(value) -> str:
    return re.sub(r"[^0-9a-zа-яё]", "", (value or "").lower())


def weak_link_signals(supplier, dealer) -> list[str]:
    """
    Слабые признаки связи снабженца и дилера: оценку НЕ блокируют (у мобильных операторов один IP на многих,
    адреса бывают в одном здании), но помечают её для модератора.
    """
    from apps.audit.models import AuditAction, AuditLog

    signals = []
    su, du = supplier.user, dealer.user
    since = timezone.now() - timedelta(days=SHARED_IP_DAYS)
    ips = AuditLog.objects.filter(action=AuditAction.LOGIN, created_at__gte=since, ip__isnull=False)
    supplier_ips = set(ips.filter(actor=su).values_list("ip", flat=True))
    if supplier_ips and ips.filter(actor=du, ip__in=supplier_ips).exists():
        signals.append(_("входили с одного IP"))
    address = _norm_address(supplier.company_address)
    if len(address) >= 8 and address == _norm_address(dealer.warehouse_address):
        signals.append(_("совпадает адрес"))
    s_domain, d_domain = su.email.rsplit("@", 1)[-1].lower(), du.email.rsplit("@", 1)[-1].lower()
    if s_domain == d_domain and s_domain not in PUBLIC_EMAIL_DOMAINS:
        signals.append(_("одинаковый корпоративный домен почты"))
    return signals


# --- Оценка снабженца ------------------------------------------------------------------------------


def review_deadline(order):
    return order.completed_at + timedelta(days=REVIEW_DAYS) if order.completed_at else None


def review_block_reason(order, user) -> str:
    """Почему оценить нельзя ('' — можно)."""
    from apps.orders.models import OrderStatus

    if not (user.is_authenticated and user.is_supplier and order.supplier.user_id == user.pk):
        return _("Оценить может только снабженец, оформивший заказ.")
    if order.status != OrderStatus.COMPLETED:
        return _("Оценить можно после завершения заказа.")
    if OrderReview.objects.filter(order=order).exists():
        return _("Вы уже оценили этот заказ.")
    deadline = review_deadline(order)
    if deadline is None or timezone.now() > deadline:
        return _("Срок оценки (%(d)s дней после завершения) прошёл.") % {"d": REVIEW_DAYS}
    return ""


def can_review(order, user) -> bool:
    return not review_block_reason(order, user)


def _orders_team_url(order):
    return reverse("panel:order_detail", args=[order.pk])


@transaction.atomic
def submit_review(order, user, *, quality: int, service: int, comment: str = "") -> OrderReview:
    reason = review_block_reason(order, user)
    if reason:
        raise RatingError(reason)
    if quality not in range(1, 6) or service not in range(1, 6):
        raise RatingError(_("Поставьте оценки от 1 до 5 звёзд."))
    comment = (comment or "").strip()
    if len(comment) > COMMENT_MAX:
        raise RatingError(_("Комментарий — не длиннее %(n)s символов.") % {"n": COMMENT_MAX})
    if (quality <= 2 or service <= 2) and not comment:
        raise RatingError(_("При оценке 1–2 звезды напишите, что пошло не так — мы разберёмся."))
    same = same_person(order.supplier, order.dealer)
    if same:
        raise RatingError(_("Нельзя оценить заказ у самого себя (%(why)s).") % {"why": same})

    try:
        review = OrderReview.objects.create(
            order=order, supplier=order.supplier, dealer=order.dealer, manager=order.manager,
            quality=quality, service=service, comment=mask_contacts(comment),
        )
    except IntegrityError as exc:  # два нажатия одновременно
        raise RatingError(_("Вы уже оценили этот заказ.")) from exc

    _check_suspicious(review)
    weak = weak_link_signals(order.supplier, order.dealer)
    if weak:
        _flag(review, _("Возможная связь снабженца и дилера: %(s)s") % {"s": ", ".join(str(x) for x in weak)})
    if quality <= 2 or service <= 2:
        _notify_low_rating(review)
    return review


def _check_suspicious(review: OrderReview):
    if review.quality != 5:
        return
    since = timezone.now() - timedelta(days=SUSPICIOUS_DAYS)
    fives = OrderReview.objects.filter(
        supplier=review.supplier, dealer=review.dealer, quality=5, created_at__gte=since
    ).count()
    if fives < SUSPICIOUS_FIVES:
        return
    _flag(review, _("%(n)s пятёрок от одного снабженца этому дилеру за %(d)s дней") % {
        "n": fives, "d": SUSPICIOUS_DAYS,
    })


def _flag(review: OrderReview, reason: str):
    """Пометить оценку подозрительной (причины копятся) и сообщить модераторам."""
    review.is_flagged = True
    review.flag_reason = "; ".join(x for x in (review.flag_reason, str(reason)) if x)[:300]
    review.save(update_fields=["is_flagged", "flag_reason"])
    for moderator in team_with_perm("panel.block_users"):
        notify(
            moderator, NotificationKind.SYSTEM, _("Подозрительные оценки: проверьте накрутку"),
            str(reason), url=reverse("panel:dealer_reviews") + "?flagged=1",
        )


def _notify_low_rating(review: OrderReview):
    order = review.order
    recipients = [order.manager] if order.manager_id and order.manager.is_active else team_with_perm("panel.section_orders")
    for staff in recipients:
        notify(
            staff, NotificationKind.ORDER,
            _("Низкая оценка заказа %(n)s: качество %(q)s★, обслуживание %(s)s★")
            % {"n": order.number, "q": review.quality, "s": review.service},
            review.comment[:200], url=_orders_team_url(order),
        )


def request_review(order):
    """Заказ завершён → снабженцу «Оцените заказ №…» (сайт + email)."""
    notify(
        order.supplier.user, NotificationKind.ORDER,
        _("Оцените заказ %(n)s") % {"n": order.number},
        _("Поставьте оценки качеству товара и доставке — это займёт минуту. Оценить можно в течение %(d)s дней.")
        % {"d": REVIEW_DAYS},
        url=reverse("orders:detail", args=[order.pk]) + "#review", email=True,
    )


# --- Внутренняя оценка менеджера ------------------------------------------------------------------


@transaction.atomic
def assess_dealer(order, manager, *, on_time: bool, matched: bool, problematic: bool, comment: str = ""):
    from apps.orders.models import OrderStatus

    if order.status != OrderStatus.COMPLETED:
        raise RatingError(_("Оценить дилера можно после завершения заказа."))
    assessment, _created = DealerAssessment.objects.update_or_create(
        order=order,
        defaults={"dealer": order.dealer, "manager": manager, "on_time": on_time, "matched": matched,
                  "problematic": problematic, "comment": (comment or "").strip()[:1000]},
    )
    return assessment


def orders_awaiting_assessment(qs=None):
    """Завершённые заказы без внутренней оценки дилера (напоминание менеджерам)."""
    from apps.orders.models import Order, OrderStatus

    qs = qs if qs is not None else Order.objects.all()
    return qs.filter(status=OrderStatus.COMPLETED, dealer_assessment__isnull=True)


# --- Модерация ------------------------------------------------------------------------------------


def hide_comment(review, moderator, reason: str):
    reason = (reason or "").strip()
    if not reason:
        raise RatingError(_("Укажите причину скрытия."))
    review.comment_hidden, review.hidden_reason, review.hidden_by, review.hidden_at = True, reason, moderator, timezone.now()
    review.save(update_fields=["comment_hidden", "hidden_reason", "hidden_by", "hidden_at"])
    log_action(AuditAction.REVIEW_MODERATED, actor=moderator, obj=review.order, operation="hide_comment", reason=reason)


def show_comment(review, moderator):
    review.comment_hidden, review.hidden_reason, review.hidden_by, review.hidden_at = False, "", None, None
    review.save(update_fields=["comment_hidden", "hidden_reason", "hidden_by", "hidden_at"])
    log_action(AuditAction.REVIEW_MODERATED, actor=moderator, obj=review.order, operation="show_comment")


def set_excluded(review, moderator, excluded: bool, reason: str = ""):
    """Исключить оценку из рейтинга (накрутка) или вернуть. Флаг подозрения снимается — решение принято."""
    if excluded and not (reason or "").strip():
        raise RatingError(_("Укажите причину."))
    review.excluded, review.is_flagged = excluded, False
    review.save(update_fields=["excluded", "is_flagged"])
    log_action(AuditAction.REVIEW_MODERATED, actor=moderator, obj=review.order,
               operation="exclude" if excluded else "include", reason=reason)


# --- Ручное управление уровнем (суперадмин) -------------------------------------------------------


@transaction.atomic
def freeze_level(dealer, actor, *, level: str, reason: str):
    """Понизить/зафиксировать уровень: автоматически он больше не меняется, пока не разморозят."""
    from apps.accounts.models import DealerProfile

    if not actor.is_superuser:
        raise RatingError(_("Уровень вручную меняет только суперадмин."))
    reason = (reason or "").strip()
    if not reason:
        raise RatingError(_("Укажите причину."))
    if level not in LEVEL_ORDER:
        raise RatingError(_("Неизвестный уровень."))
    dealer = DealerProfile.objects.select_for_update().get(pk=dealer.pk)
    previous = dealer.level
    dealer.level, dealer.level_frozen = level, True
    dealer.frozen_reason, dealer.frozen_by, dealer.frozen_at = reason, actor, timezone.now()
    if level != previous:
        dealer.level_changed_at = timezone.now()
    dealer.save(update_fields=["level", "level_frozen", "frozen_reason", "frozen_by", "frozen_at", "level_changed_at"])
    log_action(AuditAction.DEALER_LEVEL, actor=actor, obj=dealer.user, operation="freeze",
               level={"было": previous, "стало": level}, reason=reason)
    if level != previous:
        notify(dealer.user, NotificationKind.SYSTEM,
               _("Ваш уровень изменён на «%(level)s»") % {"level": DealerLevel(level).label},
               _("Причина: %(r)s") % {"r": reason}, url=reverse("ratings:dealer_level"), email=True)
    return dealer


def unfreeze_level(dealer, actor):
    from .signals import schedule_recalc

    if not actor.is_superuser:
        raise RatingError(_("Уровень вручную меняет только суперадмин."))
    dealer.level_frozen, dealer.frozen_reason, dealer.frozen_by, dealer.frozen_at = False, "", None, None
    dealer.save(update_fields=["level_frozen", "frozen_reason", "frozen_by", "frozen_at"])
    log_action(AuditAction.DEALER_LEVEL, actor=actor, obj=dealer.user, operation="unfreeze")
    schedule_recalc(dealer.pk)
    return dealer


# --- Споры дилера ---------------------------------------------------------------------------------

DISPUTE_CANCEL_DAYS = 30


def dispute_block_reason(dealer, *, review=None, order=None) -> str:
    """Почему дилер не может открыть спор ('' — может)."""
    from apps.orders.models import CancelFault, OrderStatus

    from .models import Dispute

    if review is not None:
        if review.dealer_id != dealer.pk:
            return _("Это не ваша оценка.")
        if review.excluded:
            return _("Оценка уже не учитывается в рейтинге.")
        if Dispute.objects.filter(kind=Dispute.Kind.REVIEW, order=review.order).exists():
            return _("Спор по этой оценке уже открыт или решён.")
        return ""
    if order is not None:
        if order.dealer_id != dealer.pk:
            return _("Это не ваш заказ.")
        if order.status != OrderStatus.CANCELLED or order.cancel_fault != CancelFault.DEALER:
            return _("Оспорить можно только отмену «по вине дилера».")
        if order.updated_at < timezone.now() - timedelta(days=DISPUTE_CANCEL_DAYS):
            return _("Срок для спора (%(d)s дней) прошёл.") % {"d": DISPUTE_CANCEL_DAYS}
        if Dispute.objects.filter(kind=Dispute.Kind.CANCEL, order=order).exists():
            return _("Спор по этой отмене уже открыт или решён.")
        return ""
    return _("Не указано, что оспаривается.")


@transaction.atomic
def open_dispute(dealer, *, text: str, review=None, order=None):
    from .models import Dispute

    reason = dispute_block_reason(dealer, review=review, order=order)
    if reason:
        raise RatingError(reason)
    text = (text or "").strip()
    if len(text) < 10:
        raise RatingError(_("Опишите, почему вы не согласны (хотя бы пару предложений)."))
    kind = Dispute.Kind.REVIEW if review is not None else Dispute.Kind.CANCEL
    try:
        dispute = Dispute.objects.create(
            kind=kind, dealer=dealer, order=review.order if review is not None else order, review=review,
            text=mask_contacts(text[:1000]),
        )
    except IntegrityError as exc:
        raise RatingError(_("Спор уже открыт.")) from exc
    for moderator in team_with_perm("panel.block_users"):
        notify(moderator, NotificationKind.SYSTEM,
               _("Дилер оспаривает: %(what)s") % {"what": dispute.get_kind_display().lower()},
               dispute.text[:200], url=reverse("panel:dealer_disputes"))
    return dispute


@transaction.atomic
def resolve_dispute(dispute, moderator, *, accept: bool, comment: str = ""):
    from apps.orders.models import CancelFault

    from .models import Dispute
    from .signals import schedule_recalc

    if dispute.status != Dispute.Status.OPEN:
        raise RatingError(_("Спор уже решён."))
    comment = (comment or "").strip()
    if not accept and not comment:
        raise RatingError(_("При отказе объясните дилеру причину."))
    if accept:
        if dispute.kind == Dispute.Kind.REVIEW and dispute.review_id:
            set_excluded(dispute.review, moderator, True, _("спор дилера принят"))
        elif dispute.kind == Dispute.Kind.CANCEL:
            order = dispute.order
            order.cancel_fault = CancelFault.OTHER
            order.save(update_fields=["cancel_fault"])
            schedule_recalc(dispute.dealer_id)
    dispute.status = Dispute.Status.ACCEPTED if accept else Dispute.Status.REJECTED
    dispute.resolution, dispute.resolved_by, dispute.resolved_at = comment, moderator, timezone.now()
    dispute.save(update_fields=["status", "resolution", "resolved_by", "resolved_at"])
    log_action(AuditAction.DISPUTE_RESOLVED, actor=moderator, obj=dispute.order,
               kind=dispute.kind, accepted=accept, comment=comment)
    notify(
        dispute.dealer.user, NotificationKind.SYSTEM,
        (_("Спор принят: %(what)s") if accept else _("Спор отклонён: %(what)s"))
        % {"what": dispute.get_kind_display().lower()},
        comment or (_("Оценка больше не учитывается в рейтинге.") if dispute.kind == Dispute.Kind.REVIEW
                    else _("Отмена больше не считается по вашей вине.")),
        url=reverse("ratings:dealer_reviews"), email=True,
    )
    return dispute
