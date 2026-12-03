"""Настройки для тестов (pytest-django)."""

import tempfile
from pathlib import Path

from .base import *  # noqa: F401,F403

DEBUG = False
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Celery выполняет задачи сразу, без брокера
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# Файлы тестов — во временных папках
_TMP = Path(tempfile.mkdtemp(prefix="oyandasoz-tests-"))
MEDIA_ROOT = _TMP / "media"
PRIVATE_MEDIA_ROOT = _TMP / "private_media"
STATIC_ROOT = _TMP / "static"
STATIC_ROOT.mkdir(parents=True, exist_ok=True)

# Тесты никогда не ходят во внешний API картинок
IMAGE_API_KEY = ""
IMAGE_PROVIDER = ""

# Кэш в памяти процесса (лимиты запросов в тестах; очищается перед каждым тестом в conftest)
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
SILENCED_SYSTEM_CHECKS = ["django_ratelimit.W001", "django_ratelimit.E003"]
# адрес админки в тестах — не /admin/ (проверяем, что стандартный адрес закрыт)
ADMIN_URL = "secret-admin/"
# Django admin — только суперадмину (как в бою), независимо от переменных окружения контейнера
ADMIN_SUPERUSER_ONLY = True
# Оповещения о сбоях в тестах выключены (включаются в tests/test_alerts.py)
ERROR_ALERTS_ENABLED = False
