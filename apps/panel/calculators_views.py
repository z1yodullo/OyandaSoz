"""
Калькуляторы в панели (вкладка раздела «Товары и справочник»): нормы расхода и связь материалов
со справочником. Просмотр — право раздела `catalog` (менеджер видит, но не правит), правка —
`panel.edit_catalog` (модератор, суперадмин). Каждое сохранение — запись в журнал с изменениями.
"""

from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.calculators.models import Calculator
from apps.calculators.registry import BY_SLUG
from apps.catalog.models import Grade, Product

from .catalog_views import _ctx, _require_edit, can_edit_catalog
from .sections import panel_view

NUM = {"inputmode": "decimal", "step": "any"}


def _position_choices():
    """Позиции справочника одним списком: «p:<id>» — товар (любая марка), «g:<id>» — конкретная марка."""
    choices = [("", gettext_lazy("— не связан —"))]
    grades = {}
    for grade in Grade.objects.filter(is_active=True).order_by("order", "name"):
        grades.setdefault(grade.product_id, []).append(grade)
    for product in Product.objects.filter(is_active=True).select_related("category", "unit").order_by(
        "category__order", "order", "name"
    ):
        group = [(f"p:{product.pk}", f"{product.name} ({product.unit.short_name}) — {_('любая марка')}")]
        group += [(f"g:{g.pk}", f"{product.name} {g.name}") for g in grades.get(product.pk, [])]
        choices.append((product.category.name, group))
    return choices


class CalculatorSettingsForm(forms.Form):
    """Одна форма на калькулятор: общие поля + `norm_<id>` + материалы (`pos_<id>`, `pack_<id>`, `step_<id>`)."""

    name = forms.CharField(label=gettext_lazy("Название"), max_length=100)
    description = forms.CharField(label=gettext_lazy("Описание"), max_length=255, required=False)
    reserve_percent = forms.DecimalField(label=gettext_lazy("Запас по умолчанию, %"), min_value=0, max_value=50,
                                         max_digits=5, decimal_places=2, widget=forms.NumberInput(attrs=NUM))
    is_active = forms.BooleanField(label=gettext_lazy("Показывать на сайте"), required=False)

    def __init__(self, *args, calculator, **kwargs):
        initial = {"name": calculator.name, "description": calculator.description,
                   "reserve_percent": calculator.reserve_percent, "is_active": calculator.is_active}
        super().__init__(*args, initial=initial, **kwargs)
        self.calculator = calculator
        self.norms = list(calculator.norms.all())
        self.materials = list(calculator.materials.select_related("product__unit", "grade"))
        for norm in self.norms:
            self.fields[f"norm_{norm.pk}"] = forms.DecimalField(
                label=norm.label, initial=norm.value, min_value=Decimal("0.0001"), max_value=Decimal("100000"),
                max_digits=12, decimal_places=4, widget=forms.NumberInput(attrs=NUM),
            )
        positions = _position_choices()
        for m in self.materials:
            current = f"g:{m.grade_id}" if m.grade_id else (f"p:{m.product_id}" if m.product_id else "")
            self.fields[f"pos_{m.pk}"] = forms.ChoiceField(label=m.label, choices=positions, initial=current,
                                                           required=False)
            self.fields[f"pack_{m.pk}"] = forms.DecimalField(
                label=_("%(unit)s в 1 единице справочника") % {"unit": m.base_unit}, initial=m.pack_size,
                min_value=Decimal("0.0001"), max_value=Decimal("100000"), max_digits=12, decimal_places=4,
                widget=forms.NumberInput(attrs=NUM),
            )
            self.fields[f"step_{m.pk}"] = forms.DecimalField(
                label=_("Округлять вверх до"), initial=m.step, min_value=Decimal("0.001"), max_value=Decimal("1000"),
                max_digits=8, decimal_places=3, widget=forms.NumberInput(attrs=NUM),
            )

    def norm_rows(self):
        return [(n, self[f"norm_{n.pk}"]) for n in self.norms]

    def material_rows(self):
        return [(m, self[f"pos_{m.pk}"], self[f"pack_{m.pk}"], self[f"step_{m.pk}"]) for m in self.materials]

    @staticmethod
    def _position(value):
        if not value:
            return None, None
        kind, _sep, pk = value.partition(":")
        if kind == "g":
            grade = Grade.objects.select_related("product").get(pk=pk)
            return grade.product, grade
        return Product.objects.get(pk=pk), None

    @transaction.atomic
    def save(self) -> dict:
        """Сохраняет и возвращает изменения {поле: [было, стало]} для журнала."""
        changes = {}
        calc = self.calculator
        for name in ("name", "description", "reserve_percent", "is_active"):
            new = self.cleaned_data[name]
            if getattr(calc, name) != new:
                changes[name] = [str(getattr(calc, name)), str(new)]
                setattr(calc, name, new)
        calc.save()
        for norm in self.norms:
            new = self.cleaned_data[f"norm_{norm.pk}"]
            if norm.value != new:
                changes[norm.key] = [str(norm.value), str(new)]
                norm.value = new
                norm.save(update_fields=["value"])
        for m in self.materials:
            product, grade = self._position(self.cleaned_data[f"pos_{m.pk}"])
            pack, step = self.cleaned_data[f"pack_{m.pk}"], self.cleaned_data[f"step_{m.pk}"]
            before = (m.product_id, m.grade_id, m.pack_size, m.step)
            m.product, m.grade, m.pack_size, m.step = product, grade, pack, step
            after = (m.product_id, m.grade_id, m.pack_size, m.step)
            if before != after:
                changes[f"material:{m.code}"] = [str(before), str(after)]
                m.save(update_fields=["product", "grade", "pack_size", "step"])
        return changes


@panel_view("catalog")
def calculator_list(request):
    calculators = Calculator.objects.filter(slug__in=BY_SLUG).prefetch_related("materials")
    rows = [(c, sum(1 for m in c.materials.all() if m.product_id is None)) for c in calculators]
    return render(request, "panel/calculators/list.html", _ctx(request, "calculators", rows=rows))


@panel_view("catalog")
def calculator_edit(request, pk):
    calculator = get_object_or_404(Calculator.objects.filter(slug__in=BY_SLUG), pk=pk)
    if request.method == "POST":
        _require_edit(request.user)
    form = CalculatorSettingsForm(request.POST or None, calculator=calculator)
    if not can_edit_catalog(request.user):
        for field in form.fields.values():
            field.disabled = True
    if request.method == "POST" and form.is_valid():
        changes = form.save()
        if changes:
            log_action(AuditAction.SETTINGS_CHANGED, obj=calculator, section="calculators", changes=changes)
            messages.success(request, _("Калькулятор «%(name)s» сохранён.") % {"name": calculator.name})
        else:
            messages.info(request, _("Изменений нет."))
        return redirect("panel:calculator_edit", pk=calculator.pk)
    return render(request, "panel/calculators/edit.html", _ctx(request, "calculators", calculator=calculator, form=form))
