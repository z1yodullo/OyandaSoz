"""Общие валидаторы."""

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _
from PIL import Image, UnidentifiedImageError

IMAGE_EXTENSIONS = ["jpg", "jpeg", "png", "webp"]

# Телефон вводится вручную, без подтверждения: допускаем цифры, пробелы, +, -, скобки
phone_validator = RegexValidator(
    regex=r"^\+?[\d\s\-()]{7,20}$",
    message=_("Введите номер телефона, например +992 90 123 45 67."),
)

# ИНН: только цифры, 9–12 знаков (мягкая проверка формата)
inn_validator = RegexValidator(
    regex=r"^\d{9,12}$",
    message=_("ИНН должен состоять из 9–12 цифр."),
)


def _validate_upload(file, allowed_extensions):
    """
    Проверяет загружаемый файл: расширение, размер и реальное содержимое
    (картинка открывается Pillow, PDF начинается с сигнатуры %PDF-).
    """
    ext = Path(file.name).suffix.lower().lstrip(".")
    if ext not in allowed_extensions:
        raise ValidationError(
            _("Недопустимый формат файла. Разрешены: %(ext)s."),
            params={"ext": ", ".join(allowed_extensions)},
        )

    max_bytes = settings.DOCUMENT_MAX_UPLOAD_MB * 1024 * 1024
    if file.size > max_bytes:
        raise ValidationError(
            _("Файл слишком большой (максимум %(mb)s МБ)."),
            params={"mb": settings.DOCUMENT_MAX_UPLOAD_MB},
        )

    file.seek(0)
    try:
        if ext == "pdf":
            if file.read(5) != b"%PDF-":
                raise ValidationError(_("Файл не похож на PDF-документ."))
        else:
            try:
                with Image.open(file) as img:
                    img.verify()
            except (UnidentifiedImageError, OSError, SyntaxError) as exc:
                raise ValidationError(_("Файл не похож на изображение.")) from exc
    finally:
        file.seek(0)


def validate_document_file(file):
    """Документ верификации: картинка или PDF."""
    _validate_upload(file, settings.DOCUMENT_ALLOWED_EXTENSIONS)


def validate_image_file(file):
    """Фотография (товара, склада): только картинки."""
    _validate_upload(file, IMAGE_EXTENSIONS)
