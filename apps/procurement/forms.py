from decimal import Decimal

from django import forms
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Category, Grade, Product
from apps.core.forms import int_or_none
from apps.core.models import District
from apps.listings.forms import _htmx_select
from apps.listings.models import Listing

from .models import Demand

NUMBER = {"inputmode": "decimal", "step": "0.01"}


class DemandForm(forms.ModelForm):
    """Заявка снабженца. Позиция — только из справочника (категория → товар → марка)."""

    category = forms.ModelChoiceField(
        label=_("Категория"),
        queryset=Category.objects.filter(is_active=True),
        empty_label=_("— выберите —"),
        widget=forms.Select(attrs=_htmx_select(reverse_lazy("catalog:htmx_products"), "#id_product", "form")),
    )

    class Meta:
        model = Demand
        fields = ["category", "product", "grade", "quantity", "budget_type", "budget", "district", "needed_by", "comment"]
        widgets = {
            "quantity": forms.NumberInput(attrs=NUMBER),
            "budget": forms.NumberInput(attrs=NUMBER),
            "budget_type": forms.RadioSelect,
            "needed_by": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "comment": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {"district": _("Только для информации — на подбор не влияет.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].empty_label = _("— выберите —")
        self.fields["grade"].empty_label = _("— любая —")
        self.fields["product"].widget.attrs.update(
            _htmx_select(reverse_lazy("catalog:htmx_grades"), "#id_grade", "form")
        )
        self.fields["district"].queryset = District.objects.filter(is_active=True)

        source = self.data if self.is_bound else self.initial
        product_id = int_or_none(source.get("product"))
        product = Product.objects.filter(pk=product_id, is_active=True).select_related("unit").first()
        category_id = int_or_none(source.get("category")) or (product.category_id if product else None)
        if not self.is_bound and product:
            self.initial["category"] = category_id

        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True, category_id=category_id) if category_id else Product.objects.none()
        )
        self.fields["grade"].queryset = (
            Grade.objects.filter(is_active=True, product_id=product_id) if product_id else Grade.objects.none()
        )
        self.unit = product.unit if product else None

    def clean_needed_by(self):
        value = self.cleaned_data.get("needed_by")
        if value and value < timezone.localdate():
            raise forms.ValidationError(_("Дата уже прошла."))
        return value

    def clean(self):
        cleaned = super().clean()
        category, product, grade = cleaned.get("category"), cleaned.get("product"), cleaned.get("grade")
        if product and category and product.category_id != category.pk:
            self.add_error("product", _("Товар не из выбранной категории."))
        if grade and product and grade.product_id != product.pk:
            self.add_error("grade", _("Марка не относится к выбранному товару."))
        return cleaned


class OfferForm(forms.Form):
    """Дилер выбирает свой товар для заявки (только видимые карточки той же позиции)."""

    listing = forms.ModelChoiceField(label=_("Ваш товар"), queryset=Listing.objects.none(), empty_label=None)

    def __init__(self, *args, dealer, demand, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["listing"].queryset = (
            Listing.objects.visible()
            .filter(dealer=dealer, product_id=demand.product_id)
            .select_related("product", "grade")
        )
        self.fields["listing"].label_from_instance = lambda obj: obj.title

    @property
    def has_choices(self) -> bool:
        return self.fields["listing"].queryset.exists()


class DraftForm(forms.Form):
    """
    Черновик заявки: общие поля + количество и бюджет каждой позиции (`qty_<id>`, `budget_<id>`).
    Бюджет позиции — за всё количество, необязательный.
    """

    district = forms.ModelChoiceField(
        label=_("Район объекта"), queryset=District.objects.none(), required=False, empty_label=_("— не важно —"),
        help_text=_("Только для информации — на подбор не влияет."),
    )
    needed_by = forms.DateField(label=_("Нужно к дате"), required=False,
                                widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    comment = forms.CharField(label=_("Комментарий"), required=False, max_length=2000,
                              widget=forms.Textarea(attrs={"rows": 3}),
                              help_text=_("Общий для всех позиций. Телефоны и email дилерам не показываются."))

    def __init__(self, *args, items, **kwargs):
        super().__init__(*args, **kwargs)
        self.items = list(items)
        self.fields["district"].queryset = District.objects.filter(is_active=True)
        for item in self.items:
            self.fields[f"qty_{item.pk}"] = forms.DecimalField(
                label=_("Количество"), min_value=Decimal("0.01"), max_value=Decimal("9999999"), max_digits=12,
                decimal_places=2, initial=item.quantity, widget=forms.NumberInput(attrs=NUMBER),
            )
            self.fields[f"budget_{item.pk}"] = forms.DecimalField(
                label=_("Бюджет за всё, сомони"), required=False, min_value=Decimal("0.01"),
                max_value=Decimal("9999999999"), max_digits=12, decimal_places=2,
                widget=forms.NumberInput(attrs=NUMBER),
            )

    def rows(self):
        """Для шаблона: (позиция, поле количества, поле бюджета)."""
        return [(item, self[f"qty_{item.pk}"], self[f"budget_{item.pk}"]) for item in self.items]

    def clean_needed_by(self):
        value = self.cleaned_data.get("needed_by")
        if value and value < timezone.localdate():
            raise forms.ValidationError(_("Дата уже прошла."))
        return value

    def lines(self):
        return [(item, self.cleaned_data[f"qty_{item.pk}"], self.cleaned_data.get(f"budget_{item.pk}"))
                for item in self.items]
