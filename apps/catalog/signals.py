"""Новая позиция справочника → картинка-пример генерируется в фоне (после коммита)."""

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import CatalogImage, Grade, Product


def _queue(product_id, grade_id=None):
    from .tasks import generate_position_image

    transaction.on_commit(lambda: generate_position_image.delay(product_id, grade_id))


@receiver(post_save, sender=Product)
def product_created(sender, instance, created, raw=False, **kwargs):
    # raw — загрузка fixture: картинки потом делает команда generate_catalog_images
    if created and not raw:
        _queue(instance.pk)


@receiver(post_save, sender=Grade)
def grade_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        _queue(instance.product_id, instance.pk)


@receiver(post_delete, sender=CatalogImage)
def delete_image_file(sender, instance, **kwargs):
    if instance.image:
        instance.image.delete(save=False)
