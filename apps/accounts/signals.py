"""Сигналы accounts: автосоздание профиля под роль и удаление файлов документов."""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import DealerProfile, Role, SupplierProfile, User, VerificationDocument


@receiver(post_save, sender=User)
def create_role_profile(sender, instance: User, **kwargs):
    """Как только у пользователя появилась роль — создаём ему профиль."""
    if instance.role == Role.SUPPLIER:
        SupplierProfile.objects.get_or_create(user=instance)
    elif instance.role == Role.DEALER:
        DealerProfile.objects.get_or_create(user=instance)


@receiver(post_delete, sender=VerificationDocument)
def delete_document_file(sender, instance: VerificationDocument, **kwargs):
    """Удаляем файл с диска вместе с записью, чтобы не копить чужие паспорта."""
    if instance.file:
        instance.file.delete(save=False)
