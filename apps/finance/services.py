"""
Кассы: запись операций, сторно, смены, передачи наличных. Все операции — в транзакции; касса сотрудника
блокируется (`select_for_update` по пользователю), чтобы параллельные запросы не испортили остаток.

Двойная отправка формы: в форме скрытый одноразовый ключ (`new_key()`); повтор с тем же ключом возвращает
уже созданную запись (`_existing`), а не создаёт вторую.
"""

import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import (
    EXPENSE_KINDS,
    MANUAL_KINDS,
    CashEntry,
    CashShift,
    CashTransfer,
    EntryKind,
    TransferStatus,
)

ZERO = Decimal("0.00")


class FinanceError(Exception):
    """Недопустимая финансовая операция (текст показывается пользователю)."""


def new_key() -> str:
    return uuid.uuid4().hex


def can_view_all_cash(user) -> bool:
    return bool(user.is_active and user.is_staff and user.has_perm("panel.view_all_cash"))


def cash_holders():
    """Сотрудники, у которых может быть касса: с разделом «Финансы» или с записями в кассе."""
    User = get_user_model()
    return [u for u in User.objects.filter(is_staff=True).order_by("first_name", "email")
            if u.has_perm("panel.section_finance") or u.cash_entries.exists()]


def balance(holder) -> Decimal:
    """Наличные на руках у сотрудника (сумма всех записей его кассы)."""
    return CashEntry.objects.filter(holder=holder).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]


def in_transit_from(holder) -> Decimal:
    """Отправлено, но ещё не подтверждено получателем."""
    return CashTransfer.objects.filter(sender=holder, status=TransferStatus.PENDING).aggregate(
        s=Coalesce(Sum("amount"), ZERO))["s"]


def open_shift(holder):
    return CashShift.objects.filter(holder=holder, closed_at__isnull=True).first()


def _lock(holder):
    """Блокировка кассы сотрудника на время операции."""
    get_user_model().objects.select_for_update().filter(pk=holder.pk).first()


def _existing(model, key):
    return model.objects.filter(idempotency_key=key).first() if key else None


def _create_entry(*, holder, kind, amount, user, key=None, **fields) -> CashEntry:
    entry = CashEntry(holder=holder, kind=kind, amount=amount, created_by=user, shift=open_shift(holder),
                      idempotency_key=key or None, **fields)
    entry.save()
    return entry


# --- Платежи по заказам -----------------------------------------------------------------------------

PAYMENT_SIGN = {"prepayment": 1, "balance": 1, "refund": -1, "dealer": -1}
PAYMENT_ENTRY_KIND = {"prepayment": EntryKind.CLIENT_IN, "balance": EntryKind.CLIENT_IN,
                      "refund": EntryKind.REFUND, "dealer": EntryKind.DEALER}


def record_payment(payment, user, receipt_no="") -> CashEntry:
    """Запись в кассе принявшего/выдавшего деньги для нового платежа (вызывается из orders.services)."""
    _lock(user)
    amount = payment.amount * PAYMENT_SIGN[payment.kind]
    reverses = None
    holder = user
    if payment.reverses_id:
        reverses = payment.reverses.cash_entry if hasattr(payment.reverses, "cash_entry") else None
        holder = reverses.holder if reverses else user  # сторно — в той же кассе, где была ошибка
    return _create_entry(
        holder=holder, kind=PAYMENT_ENTRY_KIND[payment.kind], amount=amount, user=user, order=payment.order,
        payment=payment, entry_date=payment.paid_at, receipt_no=receipt_no, note=payment.note, reverses=reverses,
    )


# --- Ручные операции кассы ----------------------------------------------------------------------------


@transaction.atomic
def add_entry(user, *, kind, amount, category=None, order=None, receipt_no="", note="", entry_date=None,
              key=None) -> CashEntry:
    """
    Расход (доставка, прочий) или внесение в кассу сотрудника `user`. `amount` — положительное число,
    знак ставится по основанию. Внесение — только тому, кто видит все кассы (суперадмин).
    """
    if existing := _existing(CashEntry, key):
        return existing
    if kind not in MANUAL_KINDS:
        raise FinanceError(_("Это основание записывается через заказ или передачу."))
    if amount is None or amount <= 0:
        raise FinanceError(_("Сумма должна быть больше нуля."))
    if kind == EntryKind.INCOME and not can_view_all_cash(user):
        raise FinanceError(_("Внесение в кассу оформляет суперадмин. Деньги от коллеги — через «Передачу»."))
    if kind == EntryKind.EXPENSE and category is None:
        raise FinanceError(_("Укажите категорию расхода."))
    _lock(user)
    signed = amount if kind == EntryKind.INCOME else -amount
    if signed < 0 and balance(user) + signed < 0:
        raise FinanceError(_("В кассе нет столько наличных: на руках %(b)s сом.") % {"b": balance(user)})
    try:
        with transaction.atomic():
            entry = _create_entry(holder=user, kind=kind, amount=signed, user=user, key=key, category=category,
                                  order=order, receipt_no=receipt_no, note=note,
                                  entry_date=entry_date or timezone.localdate())
    except IntegrityError:
        if existing := _existing(CashEntry, key):
            return existing
        raise
    log_action(AuditAction.CASH_ENTRY, actor=user, obj=entry, kind=entry.get_kind_display(), amount=signed,
               receipt_no=receipt_no)
    return entry


def can_reverse(user, entry) -> bool:
    return (entry.kind in MANUAL_KINDS and not entry.is_reversal and not hasattr(entry, "reversal")
            and (entry.holder_id == user.pk or can_view_all_cash(user)))


@transaction.atomic
def reverse_entry(user, entry: CashEntry, reason: str) -> CashEntry:
    """Сторно ручной записи: та же касса, обратная сумма, ссылка на исходную. Платежи — `orders.reverse_payment`."""
    entry = CashEntry.objects.select_for_update().get(pk=entry.pk)
    if not reason.strip():
        raise FinanceError(_("Укажите причину сторно."))
    if entry.kind not in MANUAL_KINDS:
        raise FinanceError(_("Платёж по заказу сторнируется в карточке заказа, передача — отменой передачи."))
    if entry.is_reversal or CashEntry.objects.filter(reverses=entry).exists():
        raise FinanceError(_("Эта запись уже сторнирована или сама является сторно."))
    if not (entry.holder_id == user.pk or can_view_all_cash(user)):
        raise FinanceError(_("Сторнировать можно только записи своей кассы."))
    _lock(entry.holder)
    reversal = _create_entry(
        holder=entry.holder, kind=entry.kind, amount=-entry.amount, user=user, category=entry.category,
        order=entry.order, receipt_no=entry.receipt_no, note=_("Сторно: %(r)s") % {"r": reason.strip()[:280]},
        reverses=entry,
    )
    log_action(AuditAction.CASH_REVERSAL, actor=user, obj=entry, amount=reversal.amount, reason=reason)
    return reversal


# --- Смены --------------------------------------------------------------------------------------------


@transaction.atomic
def open_cash_shift(user) -> CashShift:
    _lock(user)
    if open_shift(user):
        raise FinanceError(_("Смена уже открыта."))
    shift = CashShift.objects.create(holder=user, opening_balance=balance(user))
    log_action(AuditAction.CASH_SHIFT, actor=user, obj=shift, event="open", balance=shift.opening_balance)
    return shift


@transaction.atomic
def close_cash_shift(user, actual: Decimal, note: str = "") -> CashShift:
    """
    Закрытие смены: расчётный остаток = сумма кассы сейчас, расхождение = факт − расчёт.
    Расхождение — уведомление суперадминам (сайт + email) и запись в журнал. Касса не корректируется
    автоматически: решение по расхождению принимает суперадмин.
    """
    _lock(user)
    shift = open_shift(user)
    if shift is None:
        raise FinanceError(_("Открытой смены нет."))
    if actual is None or actual < 0:
        raise FinanceError(_("Введите сумму наличных (0 или больше)."))
    expected = balance(user)
    shift.closed_at = timezone.now()
    shift.expected_balance = expected
    shift.actual_balance = actual
    shift.discrepancy = actual - expected
    shift.note = note[:300]
    shift.save()
    log_action(AuditAction.CASH_SHIFT, actor=user, obj=shift, event="close", expected=expected, actual=actual,
               discrepancy=shift.discrepancy)
    if shift.discrepancy:
        who = user.get_full_name() or user.email
        for admin in get_user_model().objects.filter(is_superuser=True, is_active=True):
            notify(
                admin, NotificationKind.SYSTEM,
                _("Расхождение в кассе: %(who)s, %(d)s сом.") % {"who": who, "d": shift.discrepancy},
                _("Расчёт %(e)s сом., фактически %(a)s сом. %(n)s") % {"e": expected, "a": actual, "n": note},
                url=reverse("panel:finance_cash") + f"?holder={user.pk}", email=True,
            )
    return shift


# --- Передачи -----------------------------------------------------------------------------------------


@transaction.atomic
def create_transfer(sender, receiver, amount: Decimal, note: str = "", key=None) -> CashTransfer:
    if existing := _existing(CashTransfer, key):
        return existing
    if receiver.pk == sender.pk:
        raise FinanceError(_("Нельзя передать деньги самому себе."))
    if not (receiver.is_active and receiver.is_staff):
        raise FinanceError(_("Получатель — только активный сотрудник."))
    if amount is None or amount <= 0:
        raise FinanceError(_("Сумма должна быть больше нуля."))
    _lock(sender)
    if balance(sender) < amount:
        raise FinanceError(_("В кассе нет столько наличных: на руках %(b)s сом.") % {"b": balance(sender)})
    try:
        with transaction.atomic():
            transfer = CashTransfer.objects.create(sender=sender, receiver=receiver, amount=amount, note=note,
                                                   idempotency_key=key or None)
    except IntegrityError:
        if existing := _existing(CashTransfer, key):
            return existing
        raise
    _create_entry(holder=sender, kind=EntryKind.TRANSFER_OUT, amount=-amount, user=sender, transfer=transfer,
                  note=note)
    log_action(AuditAction.CASH_TRANSFER, actor=sender, obj=transfer, event="create", amount=amount,
               receiver=receiver.email)
    notify(receiver, NotificationKind.SYSTEM,
           _("Вам передают наличные: %(a)s сом.") % {"a": amount},
           _("От %(who)s. Подтвердите получение в разделе «Финансы → Передачи».")
           % {"who": sender.get_full_name() or sender.email},
           url=reverse("panel:finance_transfers"))
    return transfer


def _decide(transfer_pk, user, status, reason=""):
    transfer = CashTransfer.objects.select_for_update().get(pk=transfer_pk)
    if transfer.status != TransferStatus.PENDING:
        raise FinanceError(_("Передача уже обработана."))
    transfer.status = status
    transfer.decided_at = timezone.now()
    transfer.decided_by = user
    transfer.reason = reason[:300]
    transfer.save()
    return transfer


@transaction.atomic
def confirm_transfer(user, transfer: CashTransfer) -> CashTransfer:
    if transfer.receiver_id != user.pk:
        raise FinanceError(_("Подтверждает только получатель."))
    _lock(user)
    transfer = _decide(transfer.pk, user, TransferStatus.CONFIRMED)
    _create_entry(holder=user, kind=EntryKind.TRANSFER_IN, amount=transfer.amount, user=user, transfer=transfer,
                  note=transfer.note)
    log_action(AuditAction.CASH_TRANSFER, actor=user, obj=transfer, event="confirm", amount=transfer.amount)
    notify(transfer.sender, NotificationKind.SYSTEM,
           _("Передача %(a)s сом. получена") % {"a": transfer.amount}, url=reverse("panel:finance_transfers"))
    return transfer


@transaction.atomic
def return_transfer(user, transfer: CashTransfer, reason: str = "") -> CashTransfer:
    """Получатель отклоняет или отправитель отменяет — деньги возвращаются в кассу отправителя."""
    if user.pk == transfer.receiver_id:
        if not reason.strip():
            raise FinanceError(_("Укажите причину отказа."))
        status = TransferStatus.REJECTED
    elif user.pk == transfer.sender_id:
        status = TransferStatus.CANCELLED
    else:
        raise FinanceError(_("Это не ваша передача."))
    _lock(transfer.sender)
    transfer = _decide(transfer.pk, user, status, reason)
    _create_entry(holder=transfer.sender, kind=EntryKind.TRANSFER_BACK, amount=transfer.amount, user=user,
                  transfer=transfer, note=reason[:300])
    log_action(AuditAction.CASH_TRANSFER, actor=user, obj=transfer, event=status, reason=reason)
    other = transfer.sender if status == TransferStatus.REJECTED else transfer.receiver
    notify(other, NotificationKind.SYSTEM,
           _("Передача %(a)s сом.: %(s)s") % {"a": transfer.amount, "s": transfer.get_status_display().lower()},
           reason, url=reverse("panel:finance_transfers"))
    return transfer


def expense_entries(date_from, date_to):
    return CashEntry.objects.filter(kind__in=EXPENSE_KINDS, entry_date__gte=date_from, entry_date__lte=date_to)
