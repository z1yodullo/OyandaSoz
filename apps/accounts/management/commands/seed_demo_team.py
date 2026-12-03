"""
Демо-аккаунты для ручной проверки верификации и панели (только при DEBUG=True).

- демо-менеджер (группа «Менеджер») и демо-модератор (группа «Модератор» — именно он подтверждает документы:
  у менеджера раздела «Верификация» нет по правилам ролей);
- демо-дилер и демо-снабженец БЕЗ верификации (статус «Не отправлено») — пройти её с нуля.

Почта демо-адресов сразу подтверждена (письма на @example.com не уходят). Сотрудникам при первом входе нужно
подключить 2FA (Google Authenticator и т.п.) — так работает защита панели.
`--reset` — вернуть дилеру и снабженцу статус «Не отправлено» (чек-листы и документы сбрасываются), чтобы
пройти проверку ещё раз.
"""

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Role, User, VerificationStatus
from apps.accounts.roles import MANAGER_GROUP, MODERATOR_GROUP
from apps.listings.management.commands.seed_demo_listings import DEMO_PASSWORD, mark_email_verified

STAFF = [
    ("demo-manager@example.com", "Демо", "Менеджер", MANAGER_GROUP),
    ("demo-moderator@example.com", "Демо", "Модератор", MODERATOR_GROUP),
]
CLIENTS = [
    ("demo-dealer-new@example.com", "Демо", "Дилер (новый)", Role.DEALER),
    ("demo-supplier-new@example.com", "Демо", "Снабженец (новый)", Role.SUPPLIER),
]


class Command(BaseCommand):
    help = "Создаёт демо-менеджера, демо-модератора и неверифицированных демо-дилера и демо-снабженца."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Сбросить верификацию демо-дилера и снабженца.")

    def handle(self, *args, reset=False, **options):
        if not settings.DEBUG:
            raise CommandError("Демо-аккаунты создаются только при DEBUG=True.")
        call_command("setup_roles", verbosity=0)

        for email, first, last, group in STAFF:
            user, created = User.objects.get_or_create(
                email=email, defaults={"first_name": first, "last_name": last, "is_staff": True})
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            user.groups.add(Group.objects.get(name=group))
            mark_email_verified(user)
            self.stdout.write(f"{'Создан' if created else 'Уже есть'}: {email} ({group})")

        for email, first, last, role in CLIENTS:
            user, created = User.objects.get_or_create(
                email=email, defaults={"first_name": first, "last_name": last, "role": role})
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            mark_email_verified(user)
            profile = user.profile
            if reset and not created:
                user.verification_documents.all().delete()
                profile.verification_status = VerificationStatus.NOT_SUBMITTED
                profile.save()
                self.stdout.write(f"Верификация сброшена: {email}")
            else:
                self.stdout.write(f"{'Создан' if created else 'Уже есть'}: {email} "
                                  f"(верификация: {profile.get_verification_status_display()})")

        self.stdout.write(self.style.SUCCESS(f"Пароль всех демо-аккаунтов: {DEMO_PASSWORD}"))
