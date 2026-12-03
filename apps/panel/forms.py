"""Формы панели. Проверки бизнес-правил — в сервисах приложений (orders.services и т.д.), здесь только ввод."""

from decimal import Decimal

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.orders.models import PaymentKind

MONEY_ATTRS = {"inputmode": "decimal", "step": "0.01", "min": "0"}


class TermsForm(forms.Form):
    """Условия заказа. Наценку или нашу цену — одно из двух: второе пересчитается."""

    quantity = forms.DecimalField(label=_("Количество"), min_value=Decimal("0.01"), max_digits=12, decimal_places=2,
                                  widget=forms.NumberInput(attrs=MONEY_ATTRS))
    markup_percent = forms.DecimalField(label=_("Наценка, %"), min_value=Decimal("0"), max_value=Decimal("1000"),
                                        max_digits=6, decimal_places=2, widget=forms.NumberInput(attrs=MONEY_ATTRS))
    client_price = forms.DecimalField(label=_("Наша цена за единицу"), min_value=Decimal("0.01"), max_digits=12,
                                      decimal_places=2, widget=forms.NumberInput(attrs=MONEY_ATTRS))
    delivery_cost = forms.DecimalField(label=_("Доставка"), min_value=Decimal("0"), max_digits=12, decimal_places=2,
                                       widget=forms.NumberInput(attrs=MONEY_ATTRS))
    prepayment_percent = forms.DecimalField(label=_("Предоплата, %"), min_value=Decimal("0"), max_value=Decimal("100"),
                                            max_digits=6, decimal_places=2, widget=forms.NumberInput(attrs=MONEY_ATTRS))

    def __init__(self, *args, order, **kwargs):
        self.order = order
        initial = {name: getattr(order, name) for name in self.base_fields}
        super().__init__(*args, initial=initial, **kwargs)

    def changed_values(self) -> dict:
        """Только реально изменённые поля (чтобы «наценка или цена» определилась правильно)."""
        return {name: self.cleaned_data[name] for name in self.changed_data}


class NoteForm(forms.Form):
    manager_note = forms.CharField(label=_("Заметка для команды"), required=False, max_length=5000,
                                   widget=forms.Textarea(attrs={"rows": 3}))


class PaymentForm(forms.Form):
    kind = forms.ChoiceField(label=_("Тип"), choices=PaymentKind.choices)
    amount = forms.DecimalField(label=_("Сумма"), min_value=Decimal("0.01"), max_digits=12, decimal_places=2,
                                widget=forms.NumberInput(attrs=MONEY_ATTRS))
    paid_at = forms.DateField(label=_("Дата"), initial=timezone.localdate,
                              widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    note = forms.CharField(label=_("Примечание"), required=False, max_length=300)
    receipt_no = forms.CharField(label=_("№ расписки"), required=False, max_length=50)
    # одноразовый ключ формы: повторная отправка не создаст второй платёж
    idem = forms.CharField(widget=forms.HiddenInput, required=False, max_length=64)

    def clean_paid_at(self):
        value = self.cleaned_data["paid_at"]
        if value > timezone.localdate():
            raise forms.ValidationError(_("Дата платежа не может быть в будущем."))
        return value


class StatusForm(forms.Form):
    status = forms.CharField(widget=forms.HiddenInput)
    comment = forms.CharField(label=_("Комментарий"), required=False, max_length=500)


class PeriodForm(forms.Form):
    date_from = forms.DateField(label=_("С"), required=False,
                                widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    date_to = forms.DateField(label=_("По"), required=False,
                              widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))


# --- Справочник (модератор) ------------------------------------------------------------------------

from django.utils.text import slugify  # noqa: E402

from apps.catalog.models import Category, Grade, Product  # noqa: E402


class CategoryForm(forms.ModelForm):
    """Категория справочника. Наценку здесь не меняют — она в «Настройках» (суперадмин)."""

    class Meta:
        model = Category
        fields = ("name", "slug", "order", "is_active")  # иконка-эмодзи в интерфейсе больше не показывается
        help_texts = {"slug": _("Часть адреса. Пусто — заполнится из названия.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False

    def clean_slug(self):
        slug = self.cleaned_data.get("slug") or slugify(self.cleaned_data.get("name", ""), allow_unicode=True)
        if not slug:
            raise forms.ValidationError(_("Укажите адрес (slug)."))
        if Category.objects.filter(slug=slug).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Такой адрес уже занят."))
        return slug


class ProductForm(forms.ModelForm):
    """Позиция справочника: одна единица измерения на товар (правило 5)."""

    class Meta:
        model = Product
        fields = ("category", "name", "unit", "order", "is_active", "image_query", "photo_ids")
        widgets = {"photo_ids": forms.Textarea(attrs={"rows": 2})}


class GradeForm(forms.ModelForm):
    class Meta:
        model = Grade
        fields = ("name", "order")


class SuggestionReviewForm(forms.Form):
    decision = forms.ChoiceField(choices=(("accepted", _("Добавлено")), ("rejected", _("Отклонено"))))
    comment = forms.CharField(label=_("Ответ дилеру"), required=False, max_length=2000,
                              widget=forms.Textarea(attrs={"rows": 2}))


# --- Настройки и сотрудники (суперадмин) ------------------------------------------------------------

from django.contrib.auth.password_validation import validate_password  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.accounts.staff import ROLE_CHOICES  # noqa: E402
from apps.core.models import PlatformSettings  # noqa: E402
from apps.core.validators import phone_validator  # noqa: E402


class PlatformSettingsForm(forms.ModelForm):
    class Meta:
        model = PlatformSettings
        fields = ("default_markup_percent", "default_prepayment_percent")


class StaffCreateForm(forms.Form):
    email = forms.EmailField(label=_("Email"))
    first_name = forms.CharField(label=_("Имя"), max_length=150)
    last_name = forms.CharField(label=_("Фамилия"), max_length=150, required=False)
    phone = forms.CharField(label=_("Телефон"), max_length=32, required=False, validators=[phone_validator])
    role = forms.ChoiceField(label=_("Роль"), choices=ROLE_CHOICES)
    password1 = forms.CharField(label=_("Временный пароль"), widget=forms.PasswordInput(render_value=False),
                                help_text=_("Не меньше 12 символов. Передайте сотруднику лично; при первом входе он подключит 2FA."))
    password2 = forms.CharField(label=_("Пароль ещё раз"), widget=forms.PasswordInput(render_value=False))

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("Пользователь с таким email уже есть."))
        return email

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", _("Пароли не совпадают."))
        elif p1:
            probe = User(email=cleaned.get("email", ""), first_name=cleaned.get("first_name", ""),
                         last_name=cleaned.get("last_name", ""), is_staff=True)
            try:
                validate_password(p1, probe)  # для сотрудника — не меньше 12 символов
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class StaffRoleForm(forms.Form):
    role = forms.ChoiceField(label=_("Роль"), choices=ROLE_CHOICES)


# --- Рейтинги и уровни (суперадмин) ---------------------------------------------------------------

from apps.ratings.models import RatingSettings  # noqa: E402


class RatingSettingsForm(forms.ModelForm):
    class Meta:
        model = RatingSettings
        exclude = ("updated_at",)
