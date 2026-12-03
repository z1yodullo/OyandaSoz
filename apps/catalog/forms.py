from django import forms
from django.utils.translation import gettext_lazy as _

from .models import CatalogSuggestion, Category, Product


class CatalogSuggestionForm(forms.ModelForm):
    class Meta:
        model = CatalogSuggestion
        fields = ["category", "product", "proposed_product", "proposed_grade", "proposed_unit", "comment"]
        widgets = {"comment": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].required = True
        self.fields["category"].queryset = Category.objects.filter(is_active=True)
        self.fields["product"].queryset = Product.objects.filter(is_active=True).select_related("category")
        self.fields["product"].empty_label = _("— нового товара нет в справочнике —")

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("product")
        if not product and not cleaned.get("proposed_product"):
            self.add_error("proposed_product", _("Укажите новый товар или выберите существующий."))
        if product and not cleaned.get("proposed_grade"):
            self.add_error("proposed_grade", _("Для существующего товара укажите недостающую марку."))
        if product and cleaned.get("category") and product.category_id != cleaned["category"].pk:
            self.add_error("product", _("Товар не из выбранной категории."))
        return cleaned
