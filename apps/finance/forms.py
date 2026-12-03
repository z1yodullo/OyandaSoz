"""Формы касс, смен, передач и актов сверки. Скрытое поле `idem` — защита от двойной отправки."""

from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import DealerProfile, SupplierProfile

from .debts import scoped_orders
from .models import EntryKind, ExpenseCategory
from .services import can_view_all_cash, new_key

MONEY_ATTRS = {"inputmode": "decimal", "step": "0.01"}
DATE = {"type": "date"}


def money_field(label, min_value="0.01"):
    return forms.DecimalField(label=label, min_value=Decimal(min_value), max_value=Decimal("999999999"),
                              max_digits=12, decimal_places=2, widget=forms.NumberInput(attrs=MONEY_ATTRS))


class IdemForm(forms.Form):
    idem = forms.CharField(widget=forms.HiddenInput, max_length=64)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial.setdefault("idem", new_key())


class CashEntryForm(IdemForm):
    kind = forms.ChoiceField(label=_("Основание"), widget=forms.RadioSelect)
    amount = money_field(_("Сумма, сомони"))
    category = forms.ModelChoiceField(label=_("Категория расхода"), required=False,
                                      queryset=ExpenseCategory.objects.filter(is_active=True),
                                      empty_label=_("— выберите —"))
    order_number = forms.IntegerField(label=_("Заказ №"), required=False, min_value=1,
                                      help_text=_("Для доставки и расходов по конкретному заказу."))
    receipt_no = forms.CharField(label=_("№ расписки"), max_length=50, required=False)
    entry_date = forms.DateField(label=_("Дата"), initial=timezone.localdate,
                                 widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"))
    note = forms.CharField(label=_("Примечание"), max_length=300, required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        kinds = [EntryKind.DELIVERY, EntryKind.EXPENSE]
        if can_view_all_cash(user):
            kinds.append(EntryKind.INCOME)
        self.fields["kind"].choices = [(k.value, k.label) for k in kinds]
        self.fields["kind"].initial = EntryKind.EXPENSE

    def clean_entry_date(self):
        value = self.cleaned_data["entry_date"]
        if value > timezone.localdate():
            raise forms.ValidationError(_("Дата не может быть в будущем."))
        return value

    def clean(self):
        cleaned = super().clean()
        number = cleaned.get("order_number")
        cleaned["order"] = None
        if number:
            order = scoped_orders(self.user).filter(pk=number).first()
            if order is None:
                self.add_error("order_number", _("Заказ не найден среди ваших."))
            cleaned["order"] = order
        if cleaned.get("kind") == EntryKind.EXPENSE and not cleaned.get("category"):
            self.add_error("category", _("Укажите категорию расхода."))
        return cleaned


class ShiftCloseForm(forms.Form):
    actual = money_field(_("Наличных фактически, сомони"), min_value="0")
    note = forms.CharField(label=_("Комментарий"), max_length=300, required=False,
                           help_text=_("Если есть расхождение — объясните, суперадмин получит уведомление."))


class TransferForm(IdemForm):
    receiver = forms.ModelChoiceField(label=_("Кому"), queryset=get_user_model().objects.none(),
                                      empty_label=_("— сотрудник —"))
    amount = money_field(_("Сумма, сомони"))
    note = forms.CharField(label=_("Комментарий"), max_length=300, required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["receiver"].queryset = (get_user_model().objects.filter(is_staff=True, is_active=True)
                                            .exclude(pk=user.pk).order_by("first_name", "email"))
        self.fields["receiver"].label_from_instance = lambda u: u.get_full_name() or u.email


class ActForm(forms.Form):
    party = forms.ChoiceField(label=_("С кем"), choices=[("client", _("Клиент (снабженец)")),
                                                         ("dealer", _("Дилер"))], widget=forms.RadioSelect,
                              initial="client")
    client = forms.ModelChoiceField(label=_("Клиент"), required=False, queryset=SupplierProfile.objects.none(),
                                    empty_label=_("— выберите —"))
    dealer = forms.ModelChoiceField(label=_("Дилер"), required=False, queryset=DealerProfile.objects.none(),
                                    empty_label=_("— выберите —"))
    date_from = forms.DateField(label=_("С"), widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"))
    date_to = forms.DateField(label=_("По"), widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        orders = scoped_orders(user)
        self.fields["client"].queryset = SupplierProfile.objects.filter(
            pk__in=orders.values("supplier")).select_related("user")
        self.fields["client"].label_from_instance = (
            lambda p: p.company_name or p.user.get_full_name() or p.user.email)
        self.fields["dealer"].queryset = DealerProfile.objects.filter(
            pk__in=orders.values("dealer")).select_related("user")

    def clean(self):
        cleaned = super().clean()
        party = cleaned.get("party")
        if party and not cleaned.get(party):
            self.add_error(party, _("Выберите контрагента."))
        a, b = cleaned.get("date_from"), cleaned.get("date_to")
        if a and b and a > b:
            self.add_error("date_to", _("Конец периода раньше начала."))
        cleaned["profile"] = cleaned.get(party) if party else None
        return cleaned

