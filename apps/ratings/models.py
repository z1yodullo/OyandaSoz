"""
Рейтинги и уровни дилеров.

- `OrderReview` — оценка снабженца после «Завершён»: «Качество товара» (в рейтинг ДИЛЕРА) и
  «Доставка и обслуживание» (в рейтинг нашей КОМАНДЫ — менеджера заказа), комментарий (маскируется).
- `DealerAssessment` — внутренняя оценка менеджера по завершённому заказу (снабженцы не видят).
- `ListingHideEvent` — карточка дилера скрылась на 7-й день (дисциплина цен).
- `DealerScoreHistory` — точки trust score/уровня/рейтинга по дням (график в панели).
- `RatingSettings` — веса формулы trust score и пороги уровней (одна запись, правит суперадмин).
Сами показатели дилера (уровень, trust score, рейтинг…) хранятся в `accounts.DealerProfile`.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

STARS = [MinValueValidator(1), MaxValueValidator(5)]


class DealerLevel(models.TextChoices):
    NEWCOMER = "newcomer", _("Новичок")
    EXPERIENCED = "experienced", _("Опытный")
    EXPERT = "expert", _("Эксперт")


LEVEL_ORDER = [DealerLevel.NEWCOMER, DealerLevel.EXPERIENCED, DealerLevel.EXPERT]
LEVEL_ICONS = {DealerLevel.NEWCOMER: "🥉", DealerLevel.EXPERIENCED: "🥈", DealerLevel.EXPERT: "🥇"}


class OrderReview(models.Model):
    order = models.OneToOneField("orders.Order", on_delete=models.CASCADE, related_name="review", verbose_name=_("заказ"))
    supplier = models.ForeignKey(
        "accounts.SupplierProfile", on_delete=models.CASCADE, related_name="reviews", verbose_name=_("снабженец")
    )
    dealer = models.ForeignKey(
        "accounts.DealerProfile", on_delete=models.CASCADE, related_name="reviews", verbose_name=_("дилер")
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="service_reviews",
        verbose_name=_("менеджер заказа"),
    )
    quality = models.PositiveSmallIntegerField(_("качество товара"), validators=STARS)
    service = models.PositiveSmallIntegerField(_("доставка и обслуживание"), validators=STARS)
    comment = models.TextField(_("комментарий (контакты замаскированы)"), max_length=500, blank=True)
    # модерация комментария (оценка при этом остаётся)
    comment_hidden = models.BooleanField(_("комментарий скрыт"), default=False)
    hidden_reason = models.CharField(_("причина скрытия"), max_length=300, blank=True)
    hidden_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("кто скрыл"),
    )
    hidden_at = models.DateTimeField(_("когда скрыт"), null=True, blank=True)
    # защита от накруток
    is_flagged = models.BooleanField(_("подозрительная"), default=False, db_index=True)
    flag_reason = models.CharField(_("почему подозрительная"), max_length=300, blank=True)
    excluded = models.BooleanField(
        _("не учитывать в рейтинге"), default=False, help_text=_("Решение модератора (накрутка и т.п.).")
    )
    created_at = models.DateTimeField(_("создана"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = _("оценка заказа")
        verbose_name_plural = _("оценки заказов")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order} — {self.quality}★/{self.service}★"

    @property
    def is_complaint(self) -> bool:
        """Жалоба на дилера = «Качество товара» 1–2★ (если модератор не исключил оценку)."""
        return self.quality <= 2 and not self.excluded


class DealerAssessment(models.Model):
    order = models.OneToOneField(
        "orders.Order", on_delete=models.CASCADE, related_name="dealer_assessment", verbose_name=_("заказ")
    )
    dealer = models.ForeignKey(
        "accounts.DealerProfile", on_delete=models.CASCADE, related_name="assessments", verbose_name=_("дилер")
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name=_("менеджер")
    )
    on_time = models.BooleanField(_("отгрузил вовремя"))
    matched = models.BooleanField(_("сорт и количество совпали"))
    problematic = models.BooleanField(_("был проблемный"))
    comment = models.TextField(_("комментарий"), max_length=1000, blank=True)
    created_at = models.DateTimeField(_("заполнена"), auto_now_add=True)
    updated_at = models.DateTimeField(_("изменена"), auto_now=True)

    class Meta:
        verbose_name = _("внутренняя оценка дилера")
        verbose_name_plural = _("внутренние оценки дилеров")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order}: вовремя={self.on_time}, совпало={self.matched}, проблема={self.problematic}"


class Dispute(models.Model):
    """
    Спор дилера: оспаривает оценку снабженца или отмену заказа «по вине дилера». Решает модератор:
    принять — оценка исключается из рейтинга / вина в отмене меняется на «другое»; отклонить — без изменений.
    Один спор на оценку / на отменённый заказ.
    """

    class Kind(models.TextChoices):
        REVIEW = "review", _("Оценка заказа")
        CANCEL = "cancel", _("Отмена по вине дилера")

    class Status(models.TextChoices):
        OPEN = "open", _("На рассмотрении")
        ACCEPTED = "accepted", _("Принят")
        REJECTED = "rejected", _("Отклонён")

    kind = models.CharField(_("что оспаривается"), max_length=16, choices=Kind.choices)
    dealer = models.ForeignKey("accounts.DealerProfile", on_delete=models.CASCADE, related_name="disputes")
    order = models.ForeignKey("orders.Order", on_delete=models.CASCADE, related_name="disputes")
    review = models.ForeignKey(OrderReview, on_delete=models.CASCADE, null=True, blank=True, related_name="disputes")
    text = models.TextField(_("пояснение дилера (контакты замаскированы)"), max_length=1000)
    status = models.CharField(_("статус"), max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True)
    resolution = models.TextField(_("ответ модератора"), blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("кто решил"),
    )
    resolved_at = models.DateTimeField(_("решён"), null=True, blank=True)
    created_at = models.DateTimeField(_("создан"), auto_now_add=True)

    class Meta:
        verbose_name = _("спор дилера")
        verbose_name_plural = _("споры дилеров")
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["kind", "order"], name="dispute_one_per_kind_order")]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.order}"


class ListingHideEvent(models.Model):
    """Карточка дилера скрылась из каталога: цену не подтверждали 7 дней (дисциплина цен)."""

    listing = models.ForeignKey("listings.Listing", on_delete=models.CASCADE, related_name="hide_events")
    dealer = models.ForeignKey("accounts.DealerProfile", on_delete=models.CASCADE, related_name="hide_events")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = _("скрытие карточки по сроку")
        verbose_name_plural = _("скрытия карточек по сроку")


class DealerScoreHistory(models.Model):
    dealer = models.ForeignKey("accounts.DealerProfile", on_delete=models.CASCADE, related_name="score_history")
    date = models.DateField(_("дата"), db_index=True)
    trust_score = models.PositiveSmallIntegerField(_("trust score"))
    level = models.CharField(_("уровень"), max_length=16, choices=DealerLevel.choices)
    rating = models.DecimalField(_("рейтинг (байес.)"), max_digits=3, decimal_places=2)

    class Meta:
        verbose_name = _("история показателей дилера")
        verbose_name_plural = _("история показателей дилеров")
        ordering = ["date"]
        constraints = [models.UniqueConstraint(fields=["dealer", "date"], name="score_history_one_per_day")]


def _pct(default):
    return {"max_digits": 5, "decimal_places": 2, "default": Decimal(default)}


class RatingSettings(models.Model):
    """Веса формулы trust score, параметры рейтинга и пороги уровней. Всегда одна запись (pk=1)."""

    # байесовский рейтинг качества: (C·m + сумма) / (C + n)
    prior_rating = models.DecimalField(_("априорная средняя оценка (m)"), max_digits=3, decimal_places=2,
                                       default=Decimal("3.50"), validators=[MinValueValidator(1), MaxValueValidator(5)])
    prior_weight = models.PositiveSmallIntegerField(_("вес априорной оценки (C)"), default=5)
    # оценки менеджеров: доля «вовремя/совпало» со сглаживанием
    prior_manager_share = models.DecimalField(_("априорная доля «вовремя/совпало»"), max_digits=3, decimal_places=2,
                                              default=Decimal("0.70"),
                                              validators=[MinValueValidator(0), MaxValueValidator(1)])
    prior_manager_weight = models.PositiveSmallIntegerField(_("вес априорной доли"), default=3)
    # веса компонентов (баллы из 100)
    weight_quality = models.DecimalField(_("вес: качество товара"), **_pct("30"))
    weight_manager = models.DecimalField(_("вес: оценки менеджеров"), **_pct("20"))
    weight_volume = models.DecimalField(_("вес: опыт (число заказов)"), **_pct("15"))
    weight_discipline = models.DecimalField(_("вес: дисциплина цен"), **_pct("15"))
    bonus_verified = models.DecimalField(_("бонус: документы подтверждены"), **_pct("10"))
    bonus_trusted = models.DecimalField(_("бонус: «Проверенный дилер»"), **_pct("10"))
    volume_full_at = models.PositiveSmallIntegerField(_("заказов для полного балла «опыт»"), default=30)
    discipline_full_penalty_at = models.PositiveSmallIntegerField(_("скрытий за 90 дней = 0 баллов дисциплины"), default=5)
    # штрафы за последние 180 дней
    penalty_dealer_cancel = models.DecimalField(_("штраф: отмена по вине дилера"), **_pct("8"))
    penalty_problem = models.DecimalField(_("штраф: проблемный заказ"), **_pct("5"))
    penalty_complaint = models.DecimalField(_("штраф: жалоба (качество 1–2★)"), **_pct("4"))
    penalty_claim = models.DecimalField(_("штраф: претензия по вине дилера"), **_pct("6"))
    penalty_cap = models.DecimalField(_("максимум штрафов"), **_pct("40"))
    # пороги уровней
    mid_orders = models.PositiveSmallIntegerField(_("«Опытный»: заказов от"), default=5)
    mid_rating = models.DecimalField(_("«Опытный»: рейтинг от"), max_digits=3, decimal_places=2, default=Decimal("4.00"))
    mid_trust = models.PositiveSmallIntegerField(_("«Опытный»: trust score от"), default=60)
    expert_orders = models.PositiveSmallIntegerField(_("«Эксперт»: заказов от"), default=20)
    expert_rating = models.DecimalField(_("«Эксперт»: рейтинг от"), max_digits=3, decimal_places=2, default=Decimal("4.50"))
    expert_trust = models.PositiveSmallIntegerField(_("«Эксперт»: trust score от"), default=80)
    expert_no_problems_days = models.PositiveSmallIntegerField(_("«Эксперт»: без проблемных заказов, дней"), default=30)
    # запас при понижении (гистерезис): уровень не «мигает», если показатель колеблется около порога
    down_margin_trust = models.PositiveSmallIntegerField(
        _("запас при понижении: trust score"), default=5,
        help_text=_("Повышение — от порога, понижение — только ниже «порог − запас»."),
    )
    down_margin_rating = models.DecimalField(_("запас при понижении: рейтинг"), max_digits=3, decimal_places=2,
                                             default=Decimal("0.20"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("настройки рейтингов")
        verbose_name_plural = _("настройки рейтингов")

    def __str__(self):
        return str(_("Настройки рейтингов"))

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "RatingSettings":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj
