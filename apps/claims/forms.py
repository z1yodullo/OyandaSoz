"""Формы претензий: снабженец (тип, описание, до 10 фото), дилер (объяснение), менеджер (решение)."""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core.forms import MultipleFileField

from .models import MAX_PHOTOS, ClaimKind, Culprit, Decision


class ClaimForm(forms.Form):
    kind = forms.ChoiceField(label=_("Что случилось"), choices=ClaimKind.choices, widget=forms.RadioSelect)
    description = forms.CharField(
        label=_("Описание"), min_length=10, max_length=2000, widget=forms.Textarea(attrs={"rows": 4}),
        help_text=_("Сколько и чего не так. Телефоны и email в тексте будут скрыты."))
    photos = MultipleFileField(label=_("Фото (до 10)"), required=False, max_files=MAX_PHOTOS, images_only=True,
                               help_text=_("JPG, PNG или WEBP. Геоданные из фото удаляются."))


class ExplanationForm(forms.Form):
    text = forms.CharField(label=_("Ваше объяснение"), min_length=10, max_length=2000,
                           widget=forms.Textarea(attrs={"rows": 4}),
                           help_text=_("Увидят менеджер и покупатель. Контакты в тексте будут скрыты."))


class ResolveForm(forms.Form):
    decision = forms.ChoiceField(label=_("Решение"), choices=Decision.choices, widget=forms.RadioSelect)
    culprit = forms.ChoiceField(label=_("Виновник"), choices=Culprit.choices, widget=forms.RadioSelect)
    amount = forms.DecimalField(label=_("Сумма частичного возврата, сомони"), required=False,
                                min_value=Decimal("0.01"), max_digits=12, decimal_places=2,
                                widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}))
    comment = forms.CharField(label=_("Комментарий к решению"), max_length=2000,
                              widget=forms.Textarea(attrs={"rows": 3}),
                              help_text=_("Увидят покупатель и дилер."))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("decision") == Decision.PARTIAL_REFUND and not cleaned.get("amount"):
            self.add_error("amount", _("Укажите сумму возврата."))
        return cleaned
