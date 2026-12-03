"""Фоновая генерация картинок позиций справочника."""

import logging

from celery import shared_task

from .imagegen import ImageGenerationError, ImageGenerator, ImageLimitReached, ImageNotFound
from .models import Grade, Product

logger = logging.getLogger(__name__)

MAX_RETRIES = 3


@shared_task(bind=True, max_retries=MAX_RETRIES, default_retry_delay=60, rate_limit="20/m")
def generate_position_image(self, product_id, grade_id=None, force=False):
    """
    Картинка для позиции (товар или товар+марка).
    Ошибка API → заглушка уже стоит, повтор через 1, 2, 4 минуты (не больше 3 раз).
    """
    product = Product.objects.filter(pk=product_id).select_related("category", "unit").first()
    if product is None:
        return "no-product"
    grade = Grade.objects.filter(pk=grade_id, product=product).first() if grade_id else None
    if grade_id and grade is None:
        return "no-grade"
    # у товара появились марки — картинки делаем на уровне марок, а не самого товара
    if grade is None and not force and product.grades.filter(is_active=True).exists():
        return "has-grades"
    try:
        image = ImageGenerator().generate(product, grade, force=force)
    except ImageLimitReached as exc:
        logger.warning("%s — позиция %s / %s осталась с заглушкой", exc, product, grade)
        return "limit"
    except ImageNotFound as exc:
        logger.warning("%s — позиция %s / %s осталась с заглушкой", exc, product, grade)
        return "not-found"
    except ImageGenerationError as exc:
        if self.request.retries >= MAX_RETRIES:
            logger.error("Картинка для %s / %s не создана после %s попыток: %s", product, grade, MAX_RETRIES, exc)
            return "failed"
        raise self.retry(exc=exc, countdown=60 * 2 ** self.request.retries) from exc
    return "ai" if image.is_ai_generated else "placeholder"
