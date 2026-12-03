from django import forms
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Category, Grade, Product
from apps.core.forms import MultipleFileField, int_or_none
from apps.core.models import District

from .models import Listing

MAX_PHOTOS = 8


def _htmx_select(url, target, mode):
    """Атрибуты select, который подгружает варианты зависимого списка через HTMX."""
    return {
        "hx-get": url,
        "hx-target": target,
        "hx-swap": "innerHTML",
        "hx-trigger": "change",
        "hx-vals": f'{{"mode": "{mode}"}}',
    }


class CatalogFilterForm(forms.Form):
    """Фильтры и сортировка каталога (GET-параметры). Все поля необязательны."""

    SORT_CHOICES = [
        ("", _("Рекомендуем")),
        ("fresh", _("Сначала свежие")),
        ("price", _("Сначала дешёвые")),
        ("-price", _("Сначала дорогие")),
    ]

    q = forms.CharField(
        label=_("Поиск"),
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": _("Цемент М500, арматура 12…")}),
    )
    category = forms.ModelChoiceField(
        label=_("Категория"),
        queryset=Category.objects.filter(is_active=True),
        required=False,
        empty_label=_("Все"),
        widget=forms.Select(attrs=_htmx_select(reverse_lazy("catalog:htmx_products"), "#id_product", "filter")),
    )
    product = forms.ModelChoiceField(
        label=_("Товар"),
        queryset=Product.objects.filter(is_active=True),
        required=False,
        empty_label=_("Все"),
        widget=forms.Select(attrs=_htmx_select(reverse_lazy("catalog:htmx_grades"), "#id_grade", "filter")),
    )
    grade = forms.ModelChoiceField(
        label=_("Марка / сорт"), queryset=Grade.objects.filter(is_active=True), required=False, empty_label=_("Все")
    )
    price_min = forms.DecimalField(label=_("Цена от"), required=False, min_value=0, decimal_places=2)
    price_max = forms.DecimalField(label=_("Цена до"), required=False, min_value=0, decimal_places=2)
    district = forms.ModelChoiceField(
        label=_("Район"), queryset=District.objects.filter(is_active=True), required=False, empty_label=_("Любой")
    )
    verified = forms.BooleanField(label=_("Только проверенные дилеры"), required=False)
    sort = forms.ChoiceField(label=_("Сортировка"), choices=SORT_CHOICES, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # варианты зависимых списков — только для выбранных категории/товара
        data = self.data
        category_id = int_or_none(data.get("category"))
        product_id = int_or_none(data.get("product"))
        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True, category_id=category_id) if category_id else Product.objects.none()
        )
        self.fields["grade"].queryset = (
            Grade.objects.filter(is_active=True, product_id=product_id) if product_id else Grade.objects.none()
        )

    def full_clean(self):
        super().full_clean()
        # если категорию сменили, а товар/марка остались от старой — молча их сбрасываем
        if self.is_bound and hasattr(self, "cleaned_data"):
            for name in ("product", "grade"):
                if name in self.errors:
                    del self.errors[name]
                    self.cleaned_data[name] = None

    @property
    def active_count(self) -> int:
        if not self.is_bound or not hasattr(self, "cleaned_data"):
            return 0
        names = ("category", "product", "grade", "price_min", "price_max", "district", "verified")
        return sum(1 for n in names if self.cleaned_data.get(n) not in (None, "", False))


class ListingForm(forms.ModelForm):
    """Карточка товара дилера. Позиция выбирается только из справочника."""

    category = forms.ModelChoiceField(
        label=_("Категория"),
        queryset=Category.objects.filter(is_active=True),
        empty_label=_("— выберите —"),
        widget=forms.Select(attrs=_htmx_select(reverse_lazy("catalog:htmx_products"), "#id_product", "form")),
    )
    photos = MultipleFileField(
        label=_("Фотографии"),
        required=False,
        images_only=True,
        max_files=MAX_PHOTOS,
        help_text=_("До 8 фото. Сжимаются автоматически."),
    )

    class Meta:
        model = Listing
        fields = [
            "category",
            "product",
            "grade",
            "price",
            "stock_quantity",
            "min_batch",
            "description",
            "district",
            "warehouse_address",
            "is_active",
        ]
        labels = {"price": _("Ваша цена за единицу, сомони")}
        help_texts = {
            "price": _("Покупатели видят цену с нашей наценкой. Вашу цену видите только вы и наша команда.")
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "price": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}),
            "stock_quantity": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}),
            "min_batch": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}),
        }

    def __init__(self, *args, dealer, **kwargs):
        super().__init__(*args, **kwargs)
        self.dealer = dealer
        self.fields["product"].empty_label = _("— выберите —")
        self.fields["grade"].empty_label = _("— выберите —")
        self.fields["product"].widget.attrs.update(
            _htmx_select(reverse_lazy("catalog:htmx_grades"), "#id_grade", "form")
        )
        self.fields["district"].queryset = District.objects.filter(is_active=True)

        # текущие значения: из POST, из редактируемой карточки или пусто
        if self.is_bound:
            category_id = int_or_none(self.data.get("category"))
            product_id = int_or_none(self.data.get("product"))
        elif self.instance.pk:
            category_id = self.instance.product.category_id
            product_id = self.instance.product_id
            self.initial["category"] = category_id
        else:
            category_id = product_id = None
            # для новой карточки подставляем адрес и район склада из профиля
            if not self.initial.get("warehouse_address"):
                self.initial["warehouse_address"] = dealer.warehouse_address
            if not self.initial.get("district"):
                self.initial["district"] = dealer.district_id

        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True, category_id=category_id).select_related("unit")
            if category_id
            else Product.objects.none()
        )
        self.fields["grade"].queryset = (
            Grade.objects.filter(is_active=True, product_id=product_id) if product_id else Grade.objects.none()
        )
        product = Product.objects.filter(pk=product_id).select_related("unit").first() if product_id else None
        self.unit = product.unit if product else None

    def clean(self):
        cleaned = super().clean()
        category, product, grade = cleaned.get("category"), cleaned.get("product"), cleaned.get("grade")
        if product and category and product.category_id != category.pk:
            self.add_error("product", _("Товар не из выбранной категории."))
        if product:
            has_grades = product.grades.filter(is_active=True).exists()
            if has_grades and not grade:
                self.add_error("grade", _("Выберите марку / сорт."))
            if grade and grade.product_id != product.pk:
                self.add_error("grade", _("Марка не относится к выбранному товару."))
        photos = cleaned.get("photos") or []
        existing = self.instance.photos.count() if self.instance.pk else 0
        if existing + len(photos) > MAX_PHOTOS:
            self.add_error("photos", _("Всего не больше %(n)s фото у товара.") % {"n": MAX_PHOTOS})
        return cleaned
