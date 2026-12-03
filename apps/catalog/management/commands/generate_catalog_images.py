"""
Картинки-примеры для позиций справочника.

    python manage.py generate_catalog_images             # все позиции без картинки (в очередь Celery)
    python manage.py generate_catalog_images --limit 20  # не больше 20 (контроль расходов)
    python manage.py generate_catalog_images --force     # перегенерировать и существующие
    python manage.py generate_catalog_images --sync      # сразу, без воркера (для отладки)

По умолчанию (IMAGE_PROVIDER=openverse) подбираются бесплатные фото со свободной лицензией.
«Без картинки» значит «только с заглушкой» — заглушки заменяются настоящими изображениями.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.catalog.imagegen import ImageGenerationError, ImageGenerator, ImageLimitReached, iter_positions, month_usage
from apps.catalog.tasks import generate_position_image


class Command(BaseCommand):
    help = "Генерирует изображения для позиций справочника без картинки."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Перегенерировать и существующие картинки.")
        parser.add_argument("--limit", type=int, default=0, help="Не больше N позиций (0 — все).")
        parser.add_argument("--sync", action="store_true", help="Выполнить сразу, без очереди Celery.")

    def handle(self, *args, force=False, limit=0, sync=False, **options):
        generator = ImageGenerator()
        positions = list(iter_positions(missing_only=not force, real_only=generator.is_configured))
        if limit:
            positions = positions[:limit]
        mode = generator.provider.name if generator.is_configured else "SVG-заглушки (провайдер не настроен)"
        self.stdout.write(f"Позиций: {len(positions)}. Режим: {mode}. Запросов в этом месяце: {month_usage()}")
        if settings.IMAGE_MONTHLY_LIMIT and generator.is_configured and generator.provider.is_paid:
            self.stdout.write(f"Месячный лимит: {settings.IMAGE_MONTHLY_LIMIT}")

        done = 0
        for product, grade in positions:
            grade_id = grade.pk if grade else None
            if not sync:
                generate_position_image.delay(product.pk, grade_id, force)
                done += 1
                continue
            try:
                generator.generate(product, grade, force=force)
                done += 1
            except ImageLimitReached as exc:
                self.stderr.write(str(exc))
                break
            except ImageGenerationError as exc:
                self.stderr.write(f"{product} {grade or ''}: {exc}")
        verb = "Готово" if sync else "Поставлено в очередь"
        self.stdout.write(self.style.SUCCESS(f"{verb}: {done}"))
