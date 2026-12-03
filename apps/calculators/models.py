"""
Строительные калькуляторы: настройки в БД (правит модератор в панели), формулы — в `formulas.py`.

- `Calculator` — калькулятор (код = slug из `registry.CALCULATORS`), название, запас по умолчанию.
- `Norm` — норма расхода (кирпичей на 1 м², цемента на 1 м³ бетона М200 …).
- `CalcMaterial` — материал результата и его связь со справочником: товар (и марка) + сколько базовых
  единиц в одной единице справочника (мешок цемента = 50 кг) + шаг округления вверх.
"""

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

POSITIVE = [MinValueValidator(Decimal("0.0001"))]


class Calculator(models.Model):
    slug = models.SlugField(_("код"), max_length=50, unique=True)
    name = models.CharField(_("название"), max_length=100)
    description = models.CharField(_("описание"), max_length=255, blank=True)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_active = models.BooleanField(_("активен"), default=True)
    reserve_percent = models.DecimalField(
        _("запас по умолчанию, %"), max_digits=5, decimal_places=2, default=Decimal("5"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    updated_at = models.DateTimeField(_("изменён"), auto_now=True)

    class Meta:
        verbose_name = _("калькулятор")
        verbose_name_plural = _("калькуляторы")
        ordering = ["order", "name"]

    def __str__(self):
        return self.name

    def norm_values(self) -> dict[str, Decimal]:
        return {n.key: n.value for n in self.norms.all()}


class Norm(models.Model):
    calculator = models.ForeignKey(Calculator, on_delete=models.CASCADE, related_name="norms")
    key = models.CharField(_("ключ"), max_length=60)
    label = models.CharField(_("норма"), max_length=200)
    value = models.DecimalField(_("значение"), max_digits=12, decimal_places=4, validators=POSITIVE)
    unit = models.CharField(_("единица"), max_length=20, blank=True)
    note = models.CharField(_("пояснение"), max_length=255, blank=True)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)

    class Meta:
        verbose_name = _("норма расхода")
        verbose_name_plural = _("нормы расхода")
        ordering = ["calculator", "order", "pk"]
        constraints = [models.UniqueConstraint(fields=["calculator", "key"], name="calc_norm_unique_key")]

    def __str__(self):
        return f"{self.label}: {self.value} {self.unit}"


class CalcMaterial(models.Model):
    calculator = models.ForeignKey(Calculator, on_delete=models.CASCADE, related_name="materials")
    code = models.CharField(_("код"), max_length=40)
    label = models.CharField(_("материал"), max_length=100)
    base_unit = models.CharField(_("базовая единица"), max_length=10)
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("товар справочника"),
    )
    grade = models.ForeignKey(
        "catalog.Grade", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("марка"), help_text=_("Пусто — марку подскажет расчёт (бетон) или подойдёт любая."),
    )
    pack_size = models.DecimalField(
        _("базовых единиц в 1 единице справочника"), max_digits=12, decimal_places=4, default=Decimal("1"),
        validators=POSITIVE, help_text=_("Мешок цемента 50 кг → 50; тонна для кг → 1000."),
    )
    pack_label = models.CharField(_("название упаковки без связи"), max_length=40, blank=True)
    step = models.DecimalField(
        _("шаг округления вверх"), max_digits=8, decimal_places=3, default=Decimal("1"), validators=POSITIVE,
        help_text=_("1 — целые мешки и штуки, 0,1 — десятые м³."),
    )
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)

    class Meta:
        verbose_name = _("материал калькулятора")
        verbose_name_plural = _("материалы калькуляторов")
        ordering = ["calculator", "order", "pk"]
        constraints = [models.UniqueConstraint(fields=["calculator", "code"], name="calc_material_unique_code")]

    def __str__(self):
        return f"{self.calculator}: {self.label}"
