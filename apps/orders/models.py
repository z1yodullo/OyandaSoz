"""
Заказы «через нас», платежи наличными и история статусов.

Цены в заказе — СНИМОК на момент оформления (карточка дилера потом может измениться):
- `dealer_price` — цена дилера за единицу (снабженцу не показывать);
- `markup_percent` и `client_price` — наша наценка и НАША цена за единицу; менеджер может их менять,
  пока заказ не перешёл дальше «Согласован».
Сумма клиента = client_price × количество + доставка. Предоплата — % от суммы клиента
(по умолчанию из PlatformSettings, менеджер ставит 0–100).
Платежи — отдельные записи: предоплата / остаток от клиента, оплата дилеру, возврат клиенту.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

MONEY = {"max_digits": 12, "decimal_places": 2}
PERCENT = {"max_digits": 6, "decimal_places": 2}
CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def q2(value) -> Decimal:
    """Округление денег до дирамов по правилу ROUND_HALF_UP."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


class OrderStatus(models.TextChoices):
    NEW = "new", _("Новый")
    CONFIRMED = "confirmed", _("Согласован")
    PREPAID = "prepaid", _("Предоплата получена")
    DELIVERING = "delivering", _("В доставке")
    DELIVERED = "delivered", _("Доставлен")
    COMPLETED = "completed", _("Завершён")
    CANCELLED = "cancelled", _("Отменён")


# Разрешённые переходы статусов (менеджер). Отмена — до начала доставки.
TRANSITIONS = {
    OrderStatus.NEW: [OrderStatus.CONFIRMED, OrderStatus.CANCELLED],
    OrderStatus.CONFIRMED: [OrderStatus.PREPAID, OrderStatus.CANCELLED],
    OrderStatus.PREPAID: [OrderStatus.DELIVERING, OrderStatus.CANCELLED],
    OrderStatus.DELIVERING: [OrderStatus.DELIVERED],
    OrderStatus.DELIVERED: [OrderStatus.COMPLETED],
    OrderStatus.COMPLETED: [],
    OrderStatus.CANCELLED: [],
}

# Пока заказ в этих статусах, менеджер может менять цену, наценку, доставку, количество и % предоплаты
PRICE_EDITABLE_STATUSES = {OrderStatus.NEW, OrderStatus.CONFIRMED}
ACTIVE_STATUSES = [s for s in OrderStatus.values if s not in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)]


class OrderSource(models.TextChoices):
    SITE = "site", _("С сайта")
    PHONE = "phone", _("По телефону (оформил менеджер)")


class CancelFault(models.TextChoices):
    """Чья вина в отмене заказа (отмена по вине дилера снижает его trust score)."""

    CLIENT = "client", _("Клиент")
    DEALER = "dealer", _("Дилер")
    PLATFORM = "platform", _("Наша команда")
    OTHER = "other", _("Другое")


class PaymentKind(models.TextChoices):
    PREPAYMENT = "prepayment", _("Предоплата от клиента")
    BALANCE = "balance", _("Остаток от клиента")
    DEALER = "dealer", _("Оплата дилеру")
    REFUND = "refund", _("Возврат клиенту")


CLIENT_IN_KINDS = (PaymentKind.PREPAYMENT, PaymentKind.BALANCE)


def _sum(kinds):
    money = DecimalField(max_digits=14, decimal_places=2)
    return Coalesce(Sum("payments__amount", filter=Q(payments__kind__in=kinds)), Value(ZERO), output_field=money)


class OrderQuerySet(models.QuerySet):
    def with_payments(self):
        """Аннотации сумм платежей (для списков и сводки без запроса на каждый заказ)."""
        return self.annotate(
            client_in_value=_sum(CLIENT_IN_KINDS),
            refund_value=_sum([PaymentKind.REFUND]),
            dealer_paid_value=_sum([PaymentKind.DEALER]),
        )

    def active(self):
        return self.filter(status__in=ACTIVE_STATUSES)


class Order(models.Model):
    supplier = models.ForeignKey(
        "accounts.SupplierProfile", on_delete=models.PROTECT, related_name="orders", verbose_name=_("снабженец")
    )
    dealer = models.ForeignKey(
        "accounts.DealerProfile", on_delete=models.PROTECT, related_name="orders", verbose_name=_("дилер")
    )
    listing = models.ForeignKey(
        "listings.Listing", on_delete=models.SET_NULL, null=True, blank=True, related_name="orders",
        verbose_name=_("товар дилера"),
    )
    demand = models.ForeignKey(
        "procurement.Demand", on_delete=models.SET_NULL, null=True, blank=True, related_name="orders",
        verbose_name=_("заявка"),
    )
    offer = models.ForeignKey(
        "procurement.DemandOffer", on_delete=models.SET_NULL, null=True, blank=True, related_name="orders",
        verbose_name=_("предложение дилера"),
    )

    # --- Снимок товара ---
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, related_name="orders", verbose_name=_("товар"))
    grade = models.ForeignKey(
        "catalog.Grade", on_delete=models.PROTECT, null=True, blank=True, related_name="orders", verbose_name=_("марка")
    )
    title = models.CharField(_("наименование"), max_length=300)
    unit_name = models.CharField(_("единица"), max_length=20)
    quantity = models.DecimalField(_("количество"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY)

    # --- Цены (снимок; client_price/markup меняет менеджер) ---
    dealer_price = models.DecimalField(_("цена дилера за единицу"), **MONEY)
    markup_percent = models.DecimalField(
        _("наценка, %"), validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("1000"))], **PERCENT
    )
    client_price = models.DecimalField(
        _("наша цена за единицу"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY
    )
    delivery_cost = models.DecimalField(
        _("стоимость доставки"), default=ZERO, validators=[MinValueValidator(Decimal("0"))], **MONEY
    )
    prepayment_percent = models.DecimalField(
        _("предоплата, %"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
        **PERCENT,
    )

    # --- Доставка и комментарии ---
    # корректировки по претензиям (apps.claims): уменьшают сумму клиента и сумму дилеру
    client_credit = models.DecimalField(
        _("уменьшение суммы клиента по претензиям"), default=Decimal("0"), editable=False, **MONEY)
    dealer_credit = models.DecimalField(
        _("удержано с дилера по претензиям"), default=Decimal("0"), editable=False, **MONEY)
    delivery_address = models.CharField(_("адрес доставки"), max_length=300)
    desired_date = models.DateField(_("желаемая дата доставки"), null=True, blank=True)
    client_comment = models.TextField(_("комментарий клиента"), blank=True)
    manager_note = models.TextField(_("заметка менеджера"), blank=True, help_text=_("Видит только команда."))
    cancel_fault = models.CharField(
        _("чья вина в отмене"), max_length=16, choices=CancelFault.choices, blank=True,
        help_text=_("Заполняется при отмене. Отмена по вине дилера снижает его trust score."),
    )
    completed_at = models.DateTimeField(_("завершён"), null=True, blank=True, db_index=True)

    status = models.CharField(
        _("статус"), max_length=16, choices=OrderStatus.choices, default=OrderStatus.NEW, db_index=True
    )
    source = models.CharField(_("источник"), max_length=8, choices=OrderSource.choices, default=OrderSource.SITE)
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="managed_orders",
        verbose_name=_("менеджер"), limit_choices_to={"is_staff": True},
    )
    created_at = models.DateTimeField(_("создан"), auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(_("изменён"), auto_now=True)

    objects = OrderQuerySet.as_manager()

    class Meta:
        verbose_name = _("заказ")
        verbose_name_plural = _("заказы")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.number} — {self.title}"

    @property
    def number(self) -> str:
        return f"№{self.pk:06d}" if self.pk else "—"

    # --- Суммы клиента ---
    @property
    def goods_total(self) -> Decimal:
        return q2(self.client_price * self.quantity)

    @property
    def client_total(self) -> Decimal:
        """Сумма для клиента: наша цена × количество + доставка − возвраты по претензиям."""
        return self.goods_total + q2(self.delivery_cost) - self.client_credit

    @property
    def prepayment_amount(self) -> Decimal:
        return q2(self.client_total * self.prepayment_percent / 100)

    # --- Сумма дилеру и наша наценка ---
    @property
    def dealer_goods(self) -> Decimal:
        """Сумма дилеру по товару (без удержаний)."""
        return q2(self.dealer_price * self.quantity)

    @property
    def dealer_total(self) -> Decimal:
        """Сумма дилеру: цена дилера × количество − удержания по претензиям (вина дилера)."""
        return self.dealer_goods - self.dealer_credit

    @property
    def dealer_overpaid(self) -> Decimal:
        """Выплачено дилеру больше, чем ему причитается после удержания (дилер должен вернуть)."""
        return max(self.dealer_paid - self.dealer_total, ZERO)

    @property
    def margin(self) -> Decimal:
        """Наша наценка по товару (без доставки и без претензий — они в отчёте P&L отдельной строкой)."""
        return self.goods_total - self.dealer_goods

    # --- Платежи ---
    @cached_property
    def _payment_sums(self) -> dict:
        if hasattr(self, "client_in_value"):
            return {"in": self.client_in_value, "refund": self.refund_value, "dealer": self.dealer_paid_value}
        sums = {"in": ZERO, "refund": ZERO, "dealer": ZERO}
        if self.pk:
            for kind, amount in self.payments.values_list("kind", "amount"):
                if kind in CLIENT_IN_KINDS:
                    sums["in"] += amount
                elif kind == PaymentKind.REFUND:
                    sums["refund"] += amount
                elif kind == PaymentKind.DEALER:
                    sums["dealer"] += amount
        return sums

    def refresh_payments(self):
        """Сбрасывает закэшированные суммы платежей (после добавления платежа)."""
        self.__dict__.pop("_payment_sums", None)
        for name in ("client_in_value", "refund_value", "dealer_paid_value"):
            self.__dict__.pop(name, None)

    def refresh_from_db(self, *args, **kwargs):
        self.refresh_payments()
        return super().refresh_from_db(*args, **kwargs)

    @property
    def client_received(self) -> Decimal:
        """Получено от клиента (предоплата + остаток)."""
        return self._payment_sums["in"]

    @property
    def refunded(self) -> Decimal:
        return self._payment_sums["refund"]

    @property
    def client_paid(self) -> Decimal:
        """Чистыми у нас: получено от клиента минус возвраты."""
        return self.client_received - self.refunded

    @property
    def client_due(self) -> Decimal:
        """Сколько клиент ещё должен (для отменённого — 0)."""
        if self.status == OrderStatus.CANCELLED:
            return ZERO
        return max(self.client_total - self.client_paid, ZERO)

    @property
    def prepayment_due(self) -> Decimal:
        return max(self.prepayment_amount - self.client_paid, ZERO)

    @property
    def dealer_paid(self) -> Decimal:
        return self._payment_sums["dealer"]

    @property
    def dealer_due(self) -> Decimal:
        """Сколько мы ещё должны дилеру (по отменённому — 0)."""
        if self.status == OrderStatus.CANCELLED:
            return ZERO
        return max(self.dealer_total - self.dealer_paid, ZERO)

    @property
    def refund_due(self) -> Decimal:
        """По отменённому заказу: сколько нужно вернуть клиенту."""
        if self.status != OrderStatus.CANCELLED:
            return ZERO
        return max(self.client_paid, ZERO)

    @property
    def prices_editable(self) -> bool:
        return self.status in PRICE_EDITABLE_STATUSES

    def allowed_transitions(self):
        return TRANSITIONS.get(self.status, [])


class PaymentQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionDenied("Платежи нельзя изменять — только сторно.")

    def delete(self):
        raise PermissionDenied("Платежи нельзя удалять — только сторно.")


class Payment(models.Model):
    """
    Платёж наличными. Записи не редактируются и не удаляются: ошибку исправляет сторно — платёж того же
    типа с ОТРИЦАТЕЛЬНОЙ суммой и ссылкой `reverses` (все суммы по типам считаются как есть).
    Каждый платёж дублируется записью в кассе того, кто его принял (`finance.CashEntry`).
    """

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments", verbose_name=_("заказ"))
    kind = models.CharField(_("тип"), max_length=16, choices=PaymentKind.choices)
    # у сторно сумма отрицательная (валидатор — только для форм; сервис проверяет сам)
    amount = models.DecimalField(_("сумма"), **MONEY)
    reverses = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="reversal",
        verbose_name=_("сторно платежа"),
    )
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    paid_at = models.DateField(_("дата"), default=timezone.localdate)
    note = models.CharField(_("примечание"), max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("кто записал"),
    )
    created_at = models.DateTimeField(_("записано"), auto_now_add=True)

    class Meta:
        verbose_name = _("платёж (наличные)")
        verbose_name_plural = _("платежи (наличные)")
        ordering = ["paid_at", "created_at"]

    objects = PaymentQuerySet.as_manager()

    def __str__(self):
        return f"{self.get_kind_display()}: {self.amount} ({self.order.number})"

    @property
    def is_reversal(self) -> bool:
        return self.reverses_id is not None

    @property
    def cash_effect(self) -> Decimal:
        """Движение наличных: + деньги пришли (клиент), − ушли (возврат, дилеру); у сторно — наоборот."""
        return self.amount if self.kind in CLIENT_IN_KINDS else -self.amount

    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionDenied("Платёж нельзя изменить — оформите сторно.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Платёж нельзя удалить — оформите сторно.")


class OrderStatusChange(models.Model):
    """История статусов: кто и когда."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_changes", verbose_name=_("заказ"))
    from_status = models.CharField(_("был"), max_length=16, choices=OrderStatus.choices, blank=True)
    to_status = models.CharField(_("стал"), max_length=16, choices=OrderStatus.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("кто изменил"),
    )
    comment = models.CharField(_("комментарий"), max_length=500, blank=True)
    created_at = models.DateTimeField(_("когда"), auto_now_add=True)

    class Meta:
        verbose_name = _("изменение статуса")
        verbose_name_plural = _("история статусов")
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.order.number}: {self.from_status} → {self.to_status}"
