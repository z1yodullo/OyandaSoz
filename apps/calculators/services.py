"""
Расчёт по калькулятору: формула (`formulas.py`) + нормы из БД → строки в единицах справочника
→ ориентировочная стоимость по НАШИМ ценам.

Конфиденциальность: в результат попадают только min/max НАШЕЙ цены (`client_price_value`) по видимым
товарам. Цена дилера, имя дилера и число дилеров не выбираются из БД вообще. Дилеру стоимость не
считается совсем (`can_browse_catalog` — ему закрыты наши цены).
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max, Min

from apps.accounts.permissions import can_browse_catalog
from apps.catalog.models import Grade, Product
from apps.listings.models import Listing

from . import formulas
from .models import CalcMaterial, Calculator, Norm
from .registry import BY_SLUG, CALCULATORS

DISCLAIMER = ("Расчёт ориентировочный. Реальный расход зависит от материала и технологии. "
              "Для несущих конструкций проконсультируйтесь со специалистом.")
CENT = Decimal("0.01")


@dataclass
class Row:
    """Строка результата для шаблона."""

    code: str
    label: str
    amount: Decimal  # в базовой единице
    base_unit: str
    quantity: Decimal  # в единицах справочника (или упаковках без связи)
    unit: str
    note: str = ""
    optional: bool = False
    product: Product | None = None
    grade: Grade | None = None
    price_min: Decimal | None = None  # НАША цена за единицу справочника
    price_max: Decimal | None = None

    @property
    def linked(self) -> bool:
        return self.product is not None

    @property
    def total_min(self) -> Decimal | None:
        if self.price_min is None:
            return None
        return (self.price_min * self.quantity).quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def total_max(self) -> Decimal | None:
        if self.price_max is None:
            return None
        return (self.price_max * self.quantity).quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def same_unit(self) -> bool:
        return self.unit == self.base_unit and self.amount == self.quantity


@dataclass
class Outcome:
    rows: list[Row]
    info: list[tuple[str, Decimal, str]]
    show_prices: bool

    @property
    def total_min(self) -> Decimal | None:
        totals = [r.total_min for r in self.rows if not r.optional and r.total_min is not None]
        return sum(totals, Decimal("0")) if totals else None

    @property
    def total_max(self) -> Decimal | None:
        totals = [r.total_max for r in self.rows if not r.optional and r.total_max is not None]
        return sum(totals, Decimal("0")) if totals else None

    @property
    def priced_all(self) -> bool:
        return all(r.price_min is not None for r in self.rows if not r.optional)

    @property
    def can_draft(self) -> bool:
        return any(r.linked for r in self.rows)


def _grade_for(material: CalcMaterial, line: formulas.Line):
    """Марка: явно заданная в материале → подсказка расчёта (М200) → любая. (ok, grade)."""
    if material.grade_id:
        return True, material.grade
    if line.grade_hint:
        hint = line.grade_hint.upper()
        for grade in material.product.grades.filter(is_active=True):
            if grade.name.upper().startswith(hint):
                return True, grade
        # у товара есть марки, но нужной нет — не подставляем «любую» (можно заказать не тот бетон)
        return not material.product.grades.filter(is_active=True).exists(), None
    return True, None


def _row(line: formulas.Line, material: CalcMaterial | None) -> Row:
    if material is None:
        step = line.step or Decimal("0.001")
        quantity = formulas.ceil_to(line.amount, step)
        return Row(line.code, line.label, line.amount, line.unit, quantity, line.unit, line.note, line.optional)
    quantity = formulas.ceil_to(line.amount / material.pack_size, material.step).normalize()
    if quantity == quantity.to_integral_value():
        quantity = quantity.quantize(Decimal("1"))
    row = Row(line.code, line.label, line.amount, line.unit, quantity, material.pack_label or line.unit,
              line.note, line.optional)
    product = material.product
    if product is not None and product.is_active:
        ok, grade = _grade_for(material, line)
        if ok and (grade is None or grade.is_active):
            row.product, row.grade = product, grade
            row.unit = product.unit.short_name
    return row


def _add_prices(rows: list[Row]) -> None:
    """min/max НАШЕЙ цены по видимым товарам той же позиции, партия которых подходит под количество."""
    for row in rows:
        if not row.linked:
            continue
        qs = Listing.objects.visible().with_client_price().filter(
            product_id=row.product.pk, min_batch__lte=row.quantity
        )
        if row.grade is not None:
            qs = qs.filter(grade_id=row.grade.pk)
        prices = qs.aggregate(lo=Min("client_price_value"), hi=Max("client_price_value"))
        row.price_min, row.price_max = prices["lo"], prices["hi"]


def calculate(calculator: Calculator, data: dict, user) -> Outcome:
    """Расчёт по очищенным данным формы. `formulas.CalcError` пробрасывается — вьюха покажет его в форме."""
    spec = BY_SLUG[calculator.slug]
    norms = {n.key: n.value for n in spec.norms}  # запасной вариант, если норму удалили из БД
    norms.update(calculator.norm_values())
    raw = spec.compute(data, norms, data["reserve"])
    materials = {
        m.code: m for m in calculator.materials.select_related("product__unit", "grade")
    }
    rows = [_row(line, materials.get(line.code) if line.code else None) for line in raw.lines]
    show_prices = can_browse_catalog(user)
    if show_prices:
        _add_prices(rows)
    return Outcome(rows=rows, info=raw.info, show_prices=show_prices)


def form_for(calculator: Calculator, data=None):
    spec = BY_SLUG[calculator.slug]
    return spec.form(data, reserve_default=calculator.reserve_percent.normalize())


def active_calculators():
    return Calculator.objects.filter(is_active=True, slug__in=BY_SLUG)


# --- Начальные данные ----------------------------------------------------------------------------


def _find_position(product_name: str, grade_name: str):
    product = Product.objects.filter(name=product_name).first() if product_name else None
    grade = product.grades.filter(name=grade_name).first() if product and grade_name else None
    return product, grade


@transaction.atomic
def sync_calculators() -> int:
    """
    Создаёт недостающие калькуляторы, нормы и материалы из `registry` (существующие НЕ меняет —
    правки модератора сохраняются). Связь со справочником ставится по названию товара, если он есть.
    Возвращает число созданных записей.
    """
    created = 0
    for order, spec in enumerate(CALCULATORS):
        calculator, was_created = Calculator.objects.get_or_create(
            slug=spec.slug,
            defaults={"name": spec.title, "description": spec.description, "order": order * 10,
                      "reserve_percent": spec.reserve},
        )
        created += was_created
        existing_norms = set(calculator.norms.values_list("key", flat=True))
        for i, norm in enumerate(spec.norms):
            if norm.key not in existing_norms:
                Norm.objects.create(calculator=calculator, key=norm.key, label=norm.label, value=norm.value,
                                    unit=norm.unit, order=i)
                created += 1
        existing_materials = set(calculator.materials.values_list("code", flat=True))
        for i, material in enumerate(spec.materials):
            if material.code in existing_materials:
                continue
            product, grade = _find_position(material.product, material.grade)
            CalcMaterial.objects.create(
                calculator=calculator, code=material.code, label=material.label, base_unit=material.base_unit,
                product=product, grade=grade, pack_size=material.pack_size, pack_label=material.pack_label,
                step=material.step, order=i,
            )
            created += 1
    return created
