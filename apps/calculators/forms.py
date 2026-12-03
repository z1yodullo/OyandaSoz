"""
Формы калькуляторов. Все числа — Decimal с разумными пределами: мусор и гигантские значения дают
ошибку формы, а не 500. Форма работает и через GET (страницу с расчётом можно переслать ссылкой).
"""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from . import formulas as f

NUM = {"inputmode": "decimal", "step": "any"}
INT = {"inputmode": "numeric"}


def num(label, *, min_value="0.01", max_value="100000", required=True, help_text="", initial=None):
    return forms.DecimalField(
        label=label, min_value=Decimal(min_value), max_value=Decimal(max_value), max_digits=12, decimal_places=3,
        required=required, help_text=help_text, initial=initial, widget=forms.NumberInput(attrs=NUM),
    )


def count(label, *, max_value=500, initial=0):
    return forms.IntegerField(label=label, min_value=0, max_value=max_value, required=False, initial=initial,
                              widget=forms.NumberInput(attrs=INT))


def choice(label, choices, initial):
    return forms.ChoiceField(label=label, choices=list(choices.items()), initial=initial, widget=forms.RadioSelect)


class CalcForm(forms.Form):
    """Общее: запас в процентах. Значение по умолчанию — из настроек калькулятора."""

    reserve = num(_("Запас, %"), min_value="0", max_value="50",
                  help_text=_("На бой, подрезку и неровности. Обычно 5–10%."))

    # поля окон и дверей — в шаблоне выводятся отдельной группой
    opening_fields: tuple[str, ...] = ()

    def __init__(self, *args, reserve_default=Decimal("5"), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reserve"].initial = reserve_default


class WallsForm(CalcForm):
    """Стены с вычетом окон и дверей."""

    wall_length = num(_("Длина стен (сумма), м"), help_text=_("Периметр или сумма длин всех стен."))
    wall_height = num(_("Высота стен, м"), max_value="100")
    windows_count = count(_("Окна, шт"))
    window_width = num(_("Ширина окна, м"), required=False, max_value="20", initial=Decimal("1.2"))
    window_height = num(_("Высота окна, м"), required=False, max_value="20", initial=Decimal("1.4"))
    doors_count = count(_("Двери, шт"))
    door_width = num(_("Ширина двери, м"), required=False, max_value="20", initial=Decimal("0.9"))
    door_height = num(_("Высота двери, м"), required=False, max_value="20", initial=Decimal("2.1"))

    opening_fields = ("windows_count", "window_width", "window_height", "doors_count", "door_width", "door_height")

    def clean(self):
        cleaned = super().clean()
        for kind in ("window", "door"):
            if cleaned.get(f"{kind}s_count") and not (cleaned.get(f"{kind}_width") and cleaned.get(f"{kind}_height")):
                self.add_error(f"{kind}_width", _("Укажите ширину и высоту."))
        return cleaned


class BrickForm(WallsForm):
    brick_type = choice(_("Кирпич"), f.BRICK_TYPES, "single")
    thickness = choice(_("Кладка"), f.MASONRY_LABELS, "one")


class GasblockForm(WallsForm):
    thickness_mm = forms.TypedChoiceField(
        label=_("Толщина стены (блока), мм"), coerce=int, initial=300, widget=forms.RadioSelect,
        choices=[(v, str(v)) for v in (100, 150, 200, 250, 300, 375, 400)],
    )
    block_height_mm = forms.TypedChoiceField(
        label=_("Высота блока, мм"), coerce=int, initial=200, widget=forms.RadioSelect,
        choices=[(200, "200"), (250, "250")],
    )


class ConcreteForm(CalcForm):
    volume = num(_("Объём, м³"), required=False, max_value="10000",
                 help_text=_("Знаете объём — укажите его. Иначе заполните размеры ниже."))
    length = num(_("Длина, м"), required=False, max_value="1000")
    width = num(_("Ширина, м"), required=False, max_value="1000")
    height = num(_("Высота / толщина, м"), required=False, max_value="100")
    grade = choice(_("Марка бетона"), f.CONCRETE_GRADES, "m200")


class MortarForm(CalcForm):
    volume = num(_("Объём раствора, м³"), max_value="10000",
                 help_text=_("Для кирпичной кладки — около 0,23 м³ раствора на 1 м³ кладки "
                             "(или посчитайте в калькуляторе «Кирпич»)."))
    proportion = choice(_("Пропорция цемент : песок"), f.MORTAR_PROPORTIONS, "p4")


class PlasterForm(WallsForm):
    thickness_mm = num(_("Средняя толщина слоя, мм"), min_value="1", max_value="100", initial=Decimal("15"))
    kind = choice(_("Штукатурка"), f.PLASTER_KINDS, "gypsum")


class TileGlueForm(CalcForm):
    area = num(_("Площадь укладки, м²"))
    tile_size = choice(_("Размер плитки (большая сторона)"), f.TILE_SIZES, "s30_40")


class ScreedForm(CalcForm):
    area = num(_("Площадь пола, м²"))
    thickness_mm = num(_("Толщина стяжки, мм"), min_value="5", max_value="200", initial=Decimal("50"))
    kind = choice(_("Из чего"), f.SCREED_KINDS, "cement_sand")


class InsulationForm(CalcForm):
    area = num(_("Площадь утепления, м²"))
    thickness_mm = num(_("Толщина, мм"), min_value="10", max_value="500", initial=Decimal("50"))
    kind = choice(_("Материал"), f.INSULATION_KINDS, "wool")


class RoofingForm(CalcForm):
    length = num(_("Длина ската (вдоль конька), м"), max_value="500")
    span = num(_("Ширина ската по горизонтали, м"), max_value="500",
               help_text=_("От конька до свеса, если смотреть сверху (проекция)."))
    angle = num(_("Угол наклона, градусы"), min_value="0", max_value="60", initial=Decimal("30"))
    slopes = forms.TypedChoiceField(label=_("Скатов"), coerce=int, initial=2, widget=forms.RadioSelect,
                                    choices=[(1, _("1 (односкатная)")), (2, _("2 (двускатная)"))])
    material = choice(_("Покрытие"), f.ROOF_MATERIALS, "profnastil")


class DrywallForm(CalcForm):
    area = num(_("Площадь, м²"))
    surface = choice(_("Что обшиваем"), f.DRYWALL_SURFACES, "wall")
    layers = forms.TypedChoiceField(label=_("Слоёв гипсокартона"), coerce=int, initial=1, widget=forms.RadioSelect,
                                    choices=[(1, "1"), (2, "2")])


class PaintForm(WallsForm):
    layers = forms.TypedChoiceField(label=_("Слоёв"), coerce=int, initial=2, widget=forms.RadioSelect,
                                    choices=[(1, "1"), (2, "2"), (3, "3")])
    kind = choice(_("Краска"), f.PAINT_KINDS, "interior")
