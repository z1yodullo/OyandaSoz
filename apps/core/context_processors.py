"""Переменные, доступные во всех шаблонах."""

from django.conf import settings


def site(request):
    return {
        "SITE_NAME": settings.SITE_NAME,
        "SITE_URL": settings.SITE_URL,
        "GOOGLE_LOGIN_ENABLED": bool(settings.GOOGLE_CLIENT_ID),
    }
