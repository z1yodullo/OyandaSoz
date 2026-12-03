"""
Заявки снабженцев и предложения дилеров.

- `Demand` — заявка: что нужно (позиция справочника, марка), сколько, бюджет, район, срок.
  Район — только информация, в автоподборе НЕ участвует.
- `DemandOffer` — отклик дилера («Предложить свой товар»): его товар привязан к заявке.
  Один дилер — один отклик на заявку (можно изменить товар, пока заявка открыта).
  Снабженец видит отклик как карточку товара с НАШЕЙ ценой, значком и районом склада — без названия
  фирмы, имени и контактов дилера. Текста от дилера нет — писать снабженцу дилер не может.
- `DemandDealerNotice` — кому из дилеров уже сообщили о заявке (чтобы не слать повторно).
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

MONEY = {"max_digits": 12, "decimal_places": 2}


class DemandStatus(models.TextChoices):
    OPEN = "open", _("Открыта")
    ORDERED = "ordered", _("Оформлен заказ")
    CLOSED = "closed", _("Закрыта")


class BudgetType(models.TextChoices):
    PER_UNIT = "per_unit", _("За единицу")
    TOTAL = "total", _("За всё количество")


class DemandQuerySet(models.QuerySet):
    def open(self):
        return self.filter(status=DemandStatus.OPEN)


class Demand(models.Model):
    supplier = models.ForeignKey(
        "accounts.SupplierProfile", on_delete=models.CASCADE, related_name="demands", verbose_name=_("снабженец")
    )
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="demands", verbose_name=_("товар")
    )
    grade = models.ForeignKey(
        "catalog.Grade",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="demands",
        verbose_name=_("марка / сорт"),
        help_text=_("Пусто — подойдёт любая марка."),
    )
    quantity = models.DecimalField(_("количество"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY)
    budget_type = models.CharField(
        _("бюджет"), max_length=16, choices=BudgetType.choices, default=BudgetType.PER_UNIT
    )
    budget = models.DecimalField(
        _("сумма бюджета, сомони"),
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text=_("Необязательно. Пусто — покажем все предложения."),
        **MONEY,
    )
    district = models.ForeignKey(
        "core.District",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="demands",
        verbose_name=_("район объекта"),
    )
    needed_by = models.DateField(_("нужно к дате"), null=True, blank=True)
    comment = models.TextField(
        _("комментарий"),
        blank=True,
        help_text=_("Детали: фасовка, доставка, время. Телефоны и email дилерам не показываются."),
    )
    status = models.CharField(
        _("статус"), max_length=16, choices=DemandStatus.choices, default=DemandStatus.OPEN, db_index=True
    )
    closed_at = models.DateTimeField(_("закрыта"), null=True, blank=True)
    created_at = models.DateTimeField(_("создана"), auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(_("изменена"), auto_now=True)

    objects = DemandQuerySet.as_manager()

    class Meta:
        verbose_name = _("заявка")
        verbose_name_plural = _("заявки")
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.pk} {self.title}"

    @property
    def title(self) -> str:
        return f"{self.product.name} {self.grade.name}" if self.grade_id else self.product.name

    @property
    def is_open(self) -> bool:
        return self.status == DemandStatus.OPEN

    @property
    def unit_budget(self):
        """Бюджет за единицу (для общего бюджета — делим на количество)."""
        if self.budget is None:
            return None
        if self.budget_type == BudgetType.TOTAL:
            return self.budget / self.quantity
        return self.budget


class OfferStatus(models.TextChoices):
    """
    Статусы отклика (видит дилер во вкладке «Мои отклики», при смене — уведомление):
    Отправлен → Выбран (снабженец заказал этот товар) / Не выбран (заказал другой) /
    Заявка закрыта (снабженец закрыл без заказа). «Отозван» — дилер сам отозвал, пока заявка открыта.
    """

    ACTIVE = "active", _("Отправлен")
    ORDERED = "ordered", _("Выбран (заказ оформлен)")
    NOT_SELECTED = "not_selected", _("Не выбран")
    DEMAND_CLOSED = "demand_closed", _("Заявка закрыта")
    WITHDRAWN = "withdrawn", _("Отозван")


class DemandOffer(models.Model):
    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="offers", verbose_name=_("заявка"))
    listing = models.ForeignKey(
        "listings.Listing", on_delete=models.CASCADE, related_name="offers", verbose_name=_("товар дилера")
    )
    dealer = models.ForeignKey(
        "accounts.DealerProfile", on_delete=models.CASCADE, related_name="offers", verbose_name=_("дилер")
    )
    status = models.CharField(
        _("статус"), max_length=16, choices=OfferStatus.choices, default=OfferStatus.ACTIVE, db_index=True
    )
    created_at = models.DateTimeField(_("создано"), auto_now_add=True)
    updated_at = models.DateTimeField(_("изменено"), auto_now=True)

    class Meta:
        verbose_name = _("отклик дилера")
        verbose_name_plural = _("отклики дилеров")
        ordering = ["-created_at"]
        constraints = [
            # один дилер — не больше одного отклика на заявку
            models.UniqueConstraint(fields=["demand", "dealer"], name="offer_unique_dealer_per_demand"),
        ]

    def __str__(self):
        return f"{self.listing} → заявка #{self.demand_id}"


class DemandDealerNotice(models.Model):
    """Отметка «дилеру уже сообщили об этой заявке» (одно уведомление на пару заявка–дилер)."""

    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="dealer_notices")
    dealer = models.ForeignKey("accounts.DealerProfile", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("уведомление дилеру о заявке")
        verbose_name_plural = _("уведомления дилерам о заявках")
        constraints = [models.UniqueConstraint(fields=["demand", "dealer"], name="notice_unique_demand_dealer")]


class SupplierMatchNotice(models.Model):
    """Отметка «снабженцу уже сообщили о подходящем товаре» (новый товар появился после заявки)."""

    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="match_notices")
    listing = models.ForeignKey("listings.Listing", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["demand", "listing"], name="match_notice_unique")]


class DemandDraft(models.Model):
    """
    Черновик заявки снабженца (один на снабженца): позиции из калькуляторов, ещё не отправленные.
    При отправке каждая позиция становится отдельной заявкой (`services.submit_draft`) — автоподбор,
    отклики и заказы работают по одной позиции справочника.
    """

    supplier = models.OneToOneField(
        "accounts.SupplierProfile", on_delete=models.CASCADE, related_name="demand_draft", verbose_name=_("снабженец")
    )
    updated_at = models.DateTimeField(_("изменён"), auto_now=True)

    class Meta:
        verbose_name = _("черновик заявки")
        verbose_name_plural = _("черновики заявок")

    def __str__(self):
        return f"Черновик #{self.pk}"


class DemandDraftItem(models.Model):
    draft = models.ForeignKey(DemandDraft, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("catalog.Product", on_delete=models.CASCADE, related_name="+", verbose_name=_("товар"))
    grade = models.ForeignKey(
        "catalog.Grade", on_delete=models.CASCADE, null=True, blank=True, related_name="+", verbose_name=_("марка")
    )
    quantity = models.DecimalField(_("количество"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY)
    source = models.CharField(_("откуда"), max_length=100, blank=True)
    created_at = models.DateTimeField(_("добавлено"), auto_now_add=True)

    class Meta:
        verbose_name = _("позиция черновика")
        verbose_name_plural = _("позиции черновика")
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.title

    @property
    def title(self) -> str:
        return f"{self.product.name} {self.grade.name}" if self.grade_id else self.product.name
