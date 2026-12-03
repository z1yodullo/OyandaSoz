"""Поддержание поискового индекса и фоновое сжатие фото."""

from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.catalog.models import Category, Grade, Product

from apps.core.models import PlatformSettings

from .models import Listing, ListingPhoto, PriceChangeReason
from .search import update_search_vector, update_search_vectors


@receiver(pre_save, sender=Listing)
def remember_old_price(sender, instance, raw=False, **kwargs):
    instance._old_price = None
    if instance.pk and not raw:
        instance._old_price = Listing.objects.filter(pk=instance.pk).values_list("price", flat=True).first()


@receiver(post_save, sender=Listing)
def listing_saved(sender, instance, created, raw=False, **kwargs):
    update_search_vector(instance)
    if raw:
        return
    # история цен: новый товар или изменилась цена дилера
    from . import price_history

    old = getattr(instance, "_old_price", None)
    if created:
        price_history.record(instance, None, PriceChangeReason.CREATED)
    elif old is not None and old != instance.price:
        price_history.record(instance, old, PriceChangeReason.PRICE)


@receiver(pre_save, sender=Category)
def remember_old_markup(sender, instance, raw=False, **kwargs):
    instance._old_markup = (Category.objects.filter(pk=instance.pk).values_list("markup_percent", flat=True).first()
                            if instance.pk and not raw else None)


@receiver(post_save, sender=Category)
def category_markup_changed(sender, instance, created, raw=False, **kwargs):
    if created or raw or getattr(instance, "_old_markup", None) == instance.markup_percent:
        return
    from . import price_history

    price_history.record_markup(Listing.objects.filter(product__category=instance))


@receiver(pre_save, sender=PlatformSettings)
def remember_default_markup(sender, instance, raw=False, **kwargs):
    instance._old_markup = (PlatformSettings.objects.filter(pk=instance.pk)
                            .values_list("default_markup_percent", flat=True).first() if not raw else None)


@receiver(post_save, sender=PlatformSettings)
def default_markup_changed(sender, instance, raw=False, **kwargs):
    old = getattr(instance, "_old_markup", None)
    if raw or old is None or old == instance.default_markup_percent:
        return
    from . import price_history

    # общая наценка касается товаров категорий без своей наценки
    price_history.record_markup(Listing.objects.filter(product__category__markup_percent__isnull=True))


@receiver(post_save, sender=Product)
def product_renamed(sender, instance, created, **kwargs):
    if not created:
        update_search_vectors(Listing.objects.filter(product=instance))


@receiver(post_save, sender=Grade)
def grade_renamed(sender, instance, created, **kwargs):
    if not created:
        update_search_vectors(Listing.objects.filter(grade=instance))


@receiver(post_save, sender=Category)
def category_renamed(sender, instance, created, **kwargs):
    if not created:
        update_search_vectors(Listing.objects.filter(product__category=instance))


@receiver(post_save, sender=ListingPhoto)
def photo_uploaded(sender, instance, created, **kwargs):
    if created and not instance.is_processed:
        from .tasks import compress_listing_photo

        photo_id = instance.pk
        transaction.on_commit(lambda: compress_listing_photo.delay(photo_id))


@receiver(post_delete, sender=ListingPhoto)
def photo_deleted(sender, instance, **kwargs):
    for field in (instance.image, instance.thumbnail):
        if field:
            field.delete(save=False)
