"""Системные проверки Django, которые ловят опасные ошибки конфигурации."""

from pathlib import Path

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register


@register(Tags.security)
def private_media_outside_public_media(app_configs, **kwargs):
    """Приватные документы не должны лежать внутри публичной папки MEDIA_ROOT."""
    private = Path(settings.PRIVATE_MEDIA_ROOT).resolve()
    public = Path(settings.MEDIA_ROOT).resolve()
    if private == public or public in private.parents:
        return [
            Error(
                "PRIVATE_MEDIA_ROOT находится внутри MEDIA_ROOT — документы станут публичными.",
                hint="Укажите для PRIVATE_MEDIA_ROOT отдельную папку.",
                id="core.E001",
            )
        ]
    return []


@register(Tags.security, deploy=True)
def admin_url_not_default(app_configs, **kwargs):
    """В продакшене админка не должна жить по очевидному адресу /admin/."""
    if settings.ADMIN_URL.strip("/") in ("admin", "django-admin", "administrator"):
        return [
            Warning(
                "Django admin доступна по очевидному адресу /%s/." % settings.ADMIN_URL.strip("/"),
                hint="Задайте неочевидный ADMIN_URL в .env, например ADMIN_URL=team-7f3k9q/.",
                id="core.W001",
            )
        ]
    return []


@register(Tags.security, deploy=True)
def staff_mfa_enabled(app_configs, **kwargs):
    if not settings.STAFF_MFA_REQUIRED:
        return [
            Warning(
                "Двухфакторная аутентификация для сотрудников выключена (STAFF_MFA_REQUIRED=False).",
                id="core.W002",
            )
        ]
    return []


@register(Tags.security, deploy=True)
def documents_encryption_key(app_configs, **kwargs):
    if not settings.DOCUMENTS_ENCRYPTION_KEY:
        return [
            Warning(
                "Ключ шифрования документов не задан — он выводится из SECRET_KEY (смена SECRET_KEY сделает "
                "паспорта нечитаемыми).",
                hint="python manage.py encrypt_documents --new-key → DOCUMENTS_ENCRYPTION_KEY в .env; храните ключ "
                     "отдельно от резервных копий.",
                id="core.W003",
            )
        ]
    return []
