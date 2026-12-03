"""Общие поля форм."""

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .validators import validate_document_file, validate_image_file


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """
    Поле для нескольких файлов (по документации Django).
    Каждый файл проверяется валидаторами по отдельности.
    `images_only=True` — только фотографии (JPG/PNG/WEBP).
    """

    def __init__(self, *args, max_files=5, images_only=False, **kwargs):
        self.max_files = max_files
        kwargs.setdefault("widget", MultipleFileInput())
        kwargs.setdefault(
            "validators", [validate_image_file if images_only else validate_document_file]
        )
        super().__init__(*args, **kwargs)
        accept = ".jpg,.jpeg,.png,.webp" + ("" if images_only else ",.pdf")
        self.widget.attrs.setdefault("accept", accept)

    def clean(self, data, initial=None):
        files = [f for f in (data if isinstance(data, (list, tuple)) else [data]) if f]
        if not files:
            if self.required:
                raise ValidationError(self.error_messages["required"], code="required")
            return []
        if len(files) > self.max_files:
            raise ValidationError(_("Не больше %(n)s файлов."), params={"n": self.max_files})
        single_clean = super().clean
        return [single_clean(f, initial) for f in files]


def int_or_none(value):
    """Безопасно приводит GET/POST-параметр к int (мусор → None, без ошибки 500)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
