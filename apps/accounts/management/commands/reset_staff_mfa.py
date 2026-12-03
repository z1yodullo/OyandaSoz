"""
Сброс 2FA сотруднику, потерявшему телефон:  python manage.py reset_staff_mfa user@example.com

После сброса сотрудник входит по паролю и сразу попадает на страницу подключения 2FA заново.
Действие записывается в журнал. Личность сотрудника перед сбросом проверьте лично.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.accounts.staff import reset_mfa


class Command(BaseCommand):
    help = "Сбрасывает двухфакторную аутентификацию сотрудника (потерян телефон)."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, email, **options):
        user = User.objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"Пользователь {email} не найден.")
        deleted = reset_mfa(None, user, via="manage.py")
        self.stdout.write(self.style.SUCCESS(
            f"2FA сброшена для {user.email} (удалено способов: {deleted}). "
            "При следующем входе сотрудник подключит приложение-аутентификатор заново."
        ))
