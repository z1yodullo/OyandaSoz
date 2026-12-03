"""Фоновые задачи товаров дилера."""

import io
import logging
from pathlib import Path

from celery import shared_task
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

from . import services

logger = logging.getLogger(__name__)

MAX_SIZE = (1600, 1600)
THUMB_SIZE = (480, 480)
JPEG_QUALITY = 82


@shared_task
def check_listing_freshness():
    """Правило 5/7 дней. Расписание (раз в час) — в админке: Periodic tasks."""
    return services.check_listing_freshness()


def _to_jpeg(img, size):
    copy = img.copy()
    copy.thumbnail(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copy.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    return buf.getvalue()


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def compress_listing_photo(self, photo_id):
    """
    Сжимает загруженное фото: поворот по EXIF, не больше 1600 px, JPEG ~82%,
    плюс миниатюра 480 px для сетки каталога (экономим мобильный трафик).
    """
    from .models import ListingPhoto

    photo = ListingPhoto.objects.filter(pk=photo_id).first()
    if photo is None or photo.is_processed:
        return
    try:
        with photo.image.open("rb") as fh, Image.open(fh) as src:
            img = ImageOps.exif_transpose(src).convert("RGB")
            full = _to_jpeg(img, MAX_SIZE)
            thumb = _to_jpeg(img, THUMB_SIZE)
    except OSError as exc:
        logger.warning("Не удалось обработать фото %s: %s", photo_id, exc)
        raise self.retry(exc=exc) from exc

    old_name = photo.image.name
    stem = Path(old_name).stem
    photo.image.save(f"{stem}.jpg", ContentFile(full), save=False)
    photo.thumbnail.save(f"{stem}_thumb.jpg", ContentFile(thumb), save=False)
    photo.is_processed = True
    photo.save(update_fields=["image", "thumbnail", "is_processed"])
    if old_name != photo.image.name:
        photo.image.storage.delete(old_name)
