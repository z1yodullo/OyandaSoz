# Celery подключается при старте Django, чтобы работал декоратор @shared_task
from .celery import app as celery_app

__all__ = ("celery_app",)
