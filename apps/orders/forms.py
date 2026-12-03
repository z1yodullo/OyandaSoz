from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import services
from .models import Order


class OrderCreateForm(forms.Form):
    """«Заказать через нас»: количество, адрес и дата доставки. Цены и доставку уточняет менеджер."""

    quantity = forms.DecimalField(
        label=_("Количество"), min_value=0.01, decimal_places=2, max_digits=12,
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}),
    )
    delivery_address = forms.CharField(label=_("Адрес доставки"), max_length=300)
    desired_date = forms.DateField(
        label=_("Желаемая дата доставки"), required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    comment = forms.CharField(
        label=_("Комментарий для менеджера"), required=False, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, listing, **kwargs):
        self.listing = listing
        super().__init__(*args, **kwargs)
        self.fields["quantity"].help_text = _("Единица: %(unit)s. Минимальная партия: %(min)s.") % {
            "unit": listing.product.unit.short_name,
            "min": f"{listing.min_batch.normalize():f}",
        }

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        try:
            services.validate_quantity(self.listing, quantity)
        except services.OrderError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return quantity

    def clean_desired_date(self):
        value = self.cleaned_data.get("desired_date")
        if value and value < timezone.localdate():
            raise forms.ValidationError(_("Дата уже прошла."))
        return value


class PhoneOrderForm(forms.Form):
    """Заказ по телефону (админка): менеджер выбирает снабженца и товар дилера по номеру/поиску."""

    supplier = forms.ModelChoiceField(
        label=_("Снабженец (подтверждённый)"),
        queryset=None,
        help_text=_("Список — только верифицированные снабженцы."),
    )
    listing = forms.ModelChoiceField(
        label=_("Товар дилера"),
        queryset=None,
        help_text=_("Только товары, видимые в каталоге. В скобках — наша цена."),
    )
    quantity = forms.DecimalField(label=_("Количество"), min_value=0.01, decimal_places=2, max_digits=12)
    delivery_address = forms.CharField(label=_("Адрес доставки"), max_length=300)
    desired_date = forms.DateField(
        label=_("Желаемая дата доставки"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    comment = forms.CharField(label=_("Комментарий клиента"), required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        from apps.accounts.models import SupplierProfile, VerificationStatus
        from apps.core.templatetags.ui import money
        from apps.listings.models import Listing

        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = SupplierProfile.objects.filter(
            verification_status=VerificationStatus.APPROVED, user__is_active=True
        ).select_related("user").order_by("user__last_name", "user__first_name")
        self.fields["supplier"].label_from_instance = lambda p: " · ".join(
            x for x in (p.user.get_full_name(), p.user.phone, p.company_name, p.user.email) if x
        )
        self.fields["listing"].queryset = Listing.objects.for_catalog().order_by(
            "product__category__order", "product__name", "client_price_value"
        )
        self.fields["listing"].label_from_instance = lambda listing: (
            f"{listing.title} — {listing.dealer} ({money(listing.client_price)} / {listing.product.unit.short_name})"
        )

    def clean(self):
        cleaned = super().clean()
        listing, quantity = cleaned.get("listing"), cleaned.get("quantity")
        if listing and quantity is not None:
            try:
                services.validate_quantity(listing, quantity)
            except services.OrderError as exc:
                self.add_error("quantity", str(exc))
        return cleaned


class StatusChangeForm(forms.Form):
    comment = forms.CharField(
        label=_("Комментарий"), required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 3})
    )


class OrderAdminForm(forms.ModelForm):
    """Форма заказа в админке: при смене наценки/цены второе значение пересчитывается сразу."""

    class Meta:
        model = Order
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        changed = set(self.changed_data)
        if changed & {"client_price", "markup_percent"}:
            for name in ("client_price", "markup_percent"):
                if name in cleaned and cleaned[name] is not None:
                    setattr(self.instance, name, cleaned[name])
            services.recalculate_prices(self.instance, changed)
            cleaned["client_price"] = self.instance.client_price
            cleaned["markup_percent"] = self.instance.markup_percent
        return cleaned
