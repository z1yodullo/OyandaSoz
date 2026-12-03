from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

from apps.accounts.roles import ROLES


class Command(BaseCommand):
    help = "Создаёт/обновляет группы команды («Менеджер», «Модератор») и их права (безопасно запускать повторно)."

    def handle(self, *args, **options):
        for name, codenames in ROLES.items():
            group, created = Group.objects.get_or_create(name=name)
            perms = []
            for codename in codenames:
                app_label, perm_codename = codename.split(".", 1)
                try:
                    perms.append(Permission.objects.get(content_type__app_label=app_label, codename=perm_codename))
                except Permission.DoesNotExist:
                    self.stderr.write(self.style.WARNING(f"Право не найдено: {codename}"))
            group.permissions.set(perms)
            verb = "создана" if created else "обновлена"
            self.stdout.write(self.style.SUCCESS(f"Группа «{name}» {verb}, прав: {len(perms)}"))
