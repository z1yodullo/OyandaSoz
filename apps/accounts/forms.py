"""Формы регистрации, профиля и верификации."""

import re

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import District
from apps.core.forms import MultipleFileField
from apps.core.validators import phone_validator

from .models import DealerProfile, Role, SupplierProfile, User, VerificationDocument

# --- Регистрация и роль -----------------------------------------------------------


class SignupExtraForm(forms.Form):
    """
    Дополнительные поля регистрации по email (подключается через ACCOUNT_SIGNUP_FORM_CLASS).
    allauth сам добавит email и пароли.
    """

    field_order = ["role", "first_name", "last_name", "email", "contact_phone", "password1", "password2"]

    role = forms.ChoiceField(
        label=_("Кто вы?"), choices=Role.choices, widget=forms.RadioSelect
    )
    first_name = forms.CharField(label=_("Имя"), max_length=150)
    last_name = forms.CharField(label=_("Фамилия"), max_length=150, required=False)
    contact_phone = forms.CharField(
        label=_("Телефон для связи"),
        max_length=32,
        required=False,
        validators=[phone_validator],
        help_text=_("Необязательно. Номер не публикуется на сайте."),
    )

    def signup(self, request, user):
        """Вызывается allauth после создания пользователя."""
        user.role = self.cleaned_data["role"]
        user.first_name = self.cleaned_data["first_name"]
        user.last_name = self.cleaned_data.get("last_name", "")
        user.phone = self.cleaned_data.get("contact_phone", "")
        user.save()


class RoleForm(forms.Form):
    """Выбор роли после входа через Google."""

    role = forms.ChoiceField(label=_("Кто вы?"), choices=Role.choices, widget=forms.RadioSelect)


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone"]


# --- Верификация ------------------------------------------------------------------


class BaseVerificationForm(forms.ModelForm):
    """Общее: телефон для связи обязателен при верификации, сохраняется в пользователя."""

    phone = forms.CharField(label=_("Телефон для связи"), max_length=32, validators=[phone_validator])

    # (имя поля формы, тип документа) — переопределяется в наследниках
    document_fields: list[tuple[str, str]] = []

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["phone"].initial = user.phone

    def documents(self):
        """Список (doc_type, файл) для services.submit_verification."""
        return [
            (doc_type, f)
            for field_name, doc_type in self.document_fields
            for f in self.cleaned_data.get(field_name, [])
        ]

    def save(self, commit=True):
        profile = super().save(commit=commit)
        self.user.phone = self.cleaned_data["phone"]
        if commit:
            self.user.save(update_fields=["phone"])
        return profile


PASSPORT_NUMBER_RE = re.compile(r"^[A-ZА-ЯЁ0-9]{5,20}$")


class SupplierVerificationForm(BaseVerificationForm):
    passport_files = MultipleFileField(
        label=_("Фото разворота паспорта"),
        max_files=3,
        help_text=_("Разворот с фотографией, все данные читаются. JPG, PNG, WEBP или PDF, до 10 МБ."),
    )
    selfie_files = MultipleFileField(
        label=_("Селфи с паспортом в руке"),
        max_files=2,
        images_only=True,
        help_text=_("Лицо и раскрытый паспорт рядом, хорошо видны. Только фото."),
    )
    document_fields = [
        ("passport_files", VerificationDocument.DocType.PASSPORT),
        ("selfie_files", VerificationDocument.DocType.PASSPORT_SELFIE),
    ]

    class Meta:
        model = SupplierProfile
        fields = [
            "work_type", "company_name", "company_inn", "company_address",
            "passport_full_name", "passport_number", "passport_expires_at",
        ]
        widgets = {
            "work_type": forms.RadioSelect,
            "passport_expires_at": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }
        help_texts = {
            "passport_full_name": _("Как написано в паспорте: фамилия, имя, отчество."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["work_type"].required = True
        self.fields["work_type"].choices = SupplierProfile.WorkType.choices
        for name in ("passport_full_name", "passport_number", "passport_expires_at"):
            self.fields[name].required = True
        if not self.initial.get("passport_full_name"):
            # подсказка из профиля; админ всё равно сверяет с паспортом
            parts = [self.user.last_name, self.user.first_name]
            self.initial["passport_full_name"] = " ".join(p for p in parts if p)

    def clean_passport_number(self):
        # пробелы и дефисы убираем, буквы — заглавные: «a 123-456» → «A123456»
        value = re.sub(r"[\s-]", "", self.cleaned_data["passport_number"]).upper()
        if not PASSPORT_NUMBER_RE.match(value):
            raise forms.ValidationError(_("Только буквы и цифры, от 5 до 20 символов."))
        return value

    def clean_passport_full_name(self):
        return " ".join(self.cleaned_data["passport_full_name"].split())

    def clean_passport_expires_at(self):
        value = self.cleaned_data["passport_expires_at"]
        if value < timezone.localdate():
            raise forms.ValidationError(_("Паспорт просрочен. Загрузите действующий паспорт."))
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("work_type") == SupplierProfile.WorkType.COMPANY:
            # для фирмы обязательны её данные
            for name in ("company_name", "company_inn", "company_address"):
                if not cleaned.get(name):
                    self.add_error(name, _("Обязательно, если вы работаете на фирму."))
        else:
            # частный проект — данные фирмы не храним
            cleaned["company_name"] = cleaned["company_inn"] = cleaned["company_address"] = ""
        return cleaned


class DealerVerificationForm(BaseVerificationForm):
    registration_files = MultipleFileField(
        label=_("Свидетельство о госрегистрации (ИП/ООО)"),
        max_files=3,
        help_text=_("Название и ИНН в свидетельстве должны совпадать с анкетой."),
    )
    inn_files = MultipleFileField(label=_("Свидетельство ИНН"), max_files=2)
    warehouse_photos = MultipleFileField(
        label=_("Фото склада"), images_only=True, help_text=_("От 1 до 5 фотографий.")
    )
    document_fields = [
        ("registration_files", VerificationDocument.DocType.REGISTRATION_CERTIFICATE),
        ("inn_files", VerificationDocument.DocType.INN_CERTIFICATE),
        ("warehouse_photos", VerificationDocument.DocType.WAREHOUSE_PHOTO),
    ]

    class Meta:
        model = DealerProfile
        fields = ["legal_form", "company_name", "inn", "warehouse_address", "district"]
        widgets = {"legal_form": forms.RadioSelect}
        help_texts = {"company_name": _("Точно как в свидетельстве о госрегистрации.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("legal_form", "company_name", "inn", "warehouse_address", "district"):
            self.fields[name].required = True
        self.fields["legal_form"].choices = DealerProfile.LegalForm.choices
        self.fields["district"].queryset = District.objects.filter(is_active=True)


class RejectVerificationForm(forms.Form):
    """Форма причины отклонения (в админке)."""

    reason = forms.CharField(
        label=_("Причина отклонения"),
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=_("Пользователь увидит этот текст и сможет исправить данные."),
    )



# --- Вход ------------------------------------------------------------------------------------

from allauth.account.forms import LoginForm as AllauthLoginForm  # noqa: E402


class LoginForm(AllauthLoginForm):
    """
    Вход allauth с понятным сообщением сразу после регистрации.

    Пароль верный, email ещё не подтверждён → allauth хочет отправить новый код, но письмо с кодом можно
    слать не чаще раза в 10 с, и он отвечает «Слишком много неудачных попыток входа» — это пугает и
    неправда. В этом случае говорим, что код уже отправлен. Настоящий подбор пароля — без изменений.
    """

    def _clean_with_password(self, credentials: dict):
        try:
            return super()._clean_with_password(credentials)
        except forms.ValidationError as exc:
            if "too_many_login_attempts" in {e.code for e in exc.error_list} and self._is_fresh_signup(credentials):
                raise forms.ValidationError(
                    _("Код подтверждения уже отправлен на %(email)s. Введите его на странице подтверждения "
                      "или подождите 10 секунд и войдите снова — придёт новый код.") % {"email": credentials.get("email")},
                    code="verification_code_already_sent",
                ) from None
            raise

    @staticmethod
    def _is_fresh_signup(credentials) -> bool:
        from allauth.account.models import EmailAddress

        from .models import User

        email, password = credentials.get("email") or "", credentials.get("password") or ""
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None or not user.check_password(password):
            return False
        return not EmailAddress.objects.filter(user=user, email__iexact=email, verified=True).exists()
