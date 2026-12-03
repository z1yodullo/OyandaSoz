"""Проверка настройки почты: отправляет тестовое письмо сразу, без Celery."""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError

from apps.notifications.emails import attach_logo, render_html


class Command(BaseCommand):
    help = "Отправить тестовое письмо (проверка SMTP): send_test_email адрес@пример.tj"

    def add_arguments(self, parser):
        parser.add_argument("to", help="Кому отправить")

    def handle(self, *args, **options):
        to = options["to"]
        self.stdout.write(
            f"Сервер: {settings.EMAIL_HOST}:{settings.EMAIL_PORT}, отправитель: {settings.DEFAULT_FROM_EMAIL}"
        )
        mirror = getattr(settings, "EMAIL_MIRROR_CONFIG", None)
        if mirror:
            self.stdout.write(f"Копия — в {mirror.get('EMAIL_HOST')}:{mirror.get('EMAIL_PORT')} (Mailpit)")
        try:
            text = "Почта настроена правильно."
            message = EmailMultiAlternatives(
                subject=f"[{settings.SITE_NAME}] Тестовое письмо",
                body=f"{text}\n\n{settings.SITE_URL}",
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[to],
            )
            message.attach_alternative(render_html("Тестовое письмо", text, settings.SITE_URL), "text/html")
            attach_logo(message)
            message.send()
        except Exception as exc:  # noqa: BLE001
            raise CommandError(f"Письмо не отправлено: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Письмо отправлено на {to}"))
