"""
Единый справочник товаров: Категория → Товар → Марка/сорт.

Единица измерения задаётся на уровне товара (одна на позицию справочника),
поэтому цены разных дилеров на одну позицию всегда сравнимы — это нужно автоподбору.
Позиции добавляет только админ; дилер может отправить предложение (CatalogSuggestion).
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


class Unit(models.Model):
    name = models.CharField(_("название"), max_length=50, unique=True)
    short_name = models.CharField(_("сокращение"), max_length=20)

    class Meta:
        verbose_name = _("единица измерения")
        verbose_name_plural = _("единицы измерения")
        ordering = ["name"]

    def __str__(self):
        return self.short_name


class Category(models.Model):
    name = models.CharField(_("название"), max_length=100, unique=True)
    slug = models.SlugField(_("slug"), max_length=100, unique=True, allow_unicode=True)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_active = models.BooleanField(_("активна"), default=True)
    icon = models.CharField(
        _("иконка"), max_length=8, default="📦", help_text=_("Эмодзи для заглушки картинки товара.")
    )
    markup_percent = models.DecimalField(
        _("наценка, %"),
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("500"))],
        help_text=_("Пусто — используется наценка по умолчанию из «Настроек платформы»."),
    )

    class Meta:
        verbose_name = _("категория")
        verbose_name_plural = _("категории")
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class Product(models.Model):
    category = models.ForeignKey(
        Category, on_delete=models.PROTECT, related_name="products", verbose_name=_("категория")
    )
    name = models.CharField(_("название"), max_length=200)
    unit = models.ForeignKey(
        Unit, on_delete=models.PROTECT, related_name="products", verbose_name=_("единица измерения")
    )
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_active = models.BooleanField(_("активен"), default=True)
    image_query = models.CharField(
        _("поиск фото (англ.)"),
        max_length=200,
        blank=True,
        help_text=_(
            "Английский запрос для поиска фото-примера: «cement bags», «steel rebar». "
            "Несколько вариантов — через «|». Пусто — название категории."
        ),
    )
    photo_ids = models.TextField(
        _("ID фото Openverse"),
        blank=True,
        help_text=_(
            "Подобранные вручную фото (ID из openverse.org через запятую). Если заданы — поиск не нужен, "
            "марки товара получают эти фото по очереди."
        ),
    )

    class Meta:
        verbose_name = _("товар справочника")
        verbose_name_plural = _("товары справочника")
        ordering = ["category__order", "order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["category", "name"], name="uniq_product_name_in_category")
        ]

    def __str__(self):
        return self.name


class Grade(models.Model):
    """Марка / сорт / типоразмер товара (М400, A500C Ø12, …)."""

    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="grades", verbose_name=_("товар")
    )
    name = models.CharField(_("марка / сорт"), max_length=100)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_active = models.BooleanField(_("активна"), default=True)

    class Meta:
        verbose_name = _("марка / сорт")
        verbose_name_plural = _("марки / сорта")
        ordering = ["order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["product", "name"], name="uniq_grade_name_in_product")
        ]

    def __str__(self):
        return self.name


class CatalogSuggestion(models.Model):
    """Предложение дилера добавить позицию в справочник. Позицию заводит админ вручную."""

    class Status(models.TextChoices):
        NEW = "new", _("Новое")
        ACCEPTED = "accepted", _("Добавлено")
        REJECTED = "rejected", _("Отклонено")

    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="catalog_suggestions",
        verbose_name=_("автор"),
    )
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, verbose_name=_("категория")
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("существующий товар"),
        help_text=_("Если товар уже есть в справочнике, а нужной марки нет."),
    )
    proposed_product = models.CharField(_("новый товар"), max_length=200, blank=True)
    proposed_grade = models.CharField(_("марка / сорт"), max_length=100, blank=True)
    proposed_unit = models.CharField(_("единица измерения"), max_length=50, blank=True)
    comment = models.TextField(_("комментарий"), blank=True)
    status = models.CharField(
        _("статус"), max_length=16, choices=Status.choices, default=Status.NEW, db_index=True
    )
    admin_comment = models.TextField(_("ответ администратора"), blank=True)
    created_at = models.DateTimeField(_("создано"), auto_now_add=True)
    reviewed_at = models.DateTimeField(_("рассмотрено"), null=True, blank=True)

    class Meta:
        verbose_name = _("предложение в справочник")
        verbose_name_plural = _("предложения в справочник")
        ordering = ["-created_at"]

    def __str__(self):
        what = self.proposed_product or (self.product.name if self.product else "")
        return f"{what} {self.proposed_grade}".strip()


# --- Изображения позиций справочника -------------------------------------------------------
# Картинка-пример для позиции (товар или товар+марка), чтобы каталог не был пустым.
# Фото дилера всегда важнее: см. apps/catalog/images.py (choose_image).

DEFAULT_PROMPT_TEMPLATE = (
    "Realistic product photo of {product} {grade}, {packaging}, construction material, "
    "plain white background, studio lighting, no text, no logos, no brand names"
)


class PromptTemplate(models.Model):
    """Шаблон промпта для генерации картинок товаров категории (правится в админке)."""

    category = models.OneToOneField(
        Category, on_delete=models.CASCADE, related_name="prompt_template", verbose_name=_("категория")
    )
    packaging = models.CharField(
        _("упаковка / вид товара (англ.)"),
        max_length=300,
        help_text=_("Как выглядит товар этой категории: «a 50 kg paper bag of cement», «a tied bundle of steel rebar»."),
    )
    template = models.TextField(
        _("шаблон промпта"),
        blank=True,
        help_text=_(
            "Пусто — общий шаблон. Подстановки: {product} — товар, {grade} — марка/сорт, "
            "{packaging} — упаковка, {unit} — единица, {category} — категория."
        ),
    )
    updated_at = models.DateTimeField(_("изменён"), auto_now=True)

    class Meta:
        verbose_name = _("шаблон промпта")
        verbose_name_plural = _("шаблоны промптов для картинок")
        ordering = ["category__order"]

    def __str__(self):
        return str(self.category)


def catalog_image_upload_to(instance, filename):
    import uuid
    from pathlib import Path

    ext = Path(filename).suffix.lower() or ".webp"
    return f"catalog/{instance.product_id}/{uuid.uuid4().hex}{ext}"


class ImageSource(models.TextChoices):
    STOCK = "stock", _("Фото со свободной лицензией")
    AI = "ai", _("Сгенерировано ИИ")
    PLACEHOLDER = "placeholder", _("Заглушка")


class CatalogImage(models.Model):
    """Изображение-пример позиции: свободное фото или ИИ-картинка (WebP), либо SVG-заглушка."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="catalog_images", verbose_name=_("товар"))
    grade = models.ForeignKey(
        Grade, on_delete=models.CASCADE, null=True, blank=True, related_name="catalog_images", verbose_name=_("марка / сорт")
    )
    image = models.FileField(_("файл"), upload_to=catalog_image_upload_to, max_length=300)
    source = models.CharField(
        _("источник"), max_length=16, choices=ImageSource.choices, default=ImageSource.PLACEHOLDER, db_index=True
    )
    is_ai_generated = models.BooleanField(_("сгенерировано ИИ"), default=False, db_index=True)
    provider = models.CharField(_("провайдер"), max_length=30, blank=True)
    prompt = models.TextField(_("промпт / поисковый запрос"), blank=True)
    # Для фото со свободной лицензией (CC BY требует указывать автора и лицензию)
    author = models.CharField(_("автор"), max_length=200, blank=True)
    license = models.CharField(_("лицензия"), max_length=50, blank=True)
    source_url = models.URLField(_("страница оригинала"), max_length=500, blank=True)
    created_at = models.DateTimeField(_("создано"), auto_now_add=True)

    class Meta:
        verbose_name = _("изображение позиции")
        verbose_name_plural = _("изображения позиций (примеры)")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "grade"], name="uniq_catalog_image_grade", condition=models.Q(grade__isnull=False)
            ),
            models.UniqueConstraint(
                fields=["product"], name="uniq_catalog_image_product", condition=models.Q(grade__isnull=True)
            ),
        ]

    def __str__(self):
        return f"{self.product.name} {self.grade.name}" if self.grade_id else self.product.name

    @property
    def is_placeholder(self) -> bool:
        return self.source == ImageSource.PLACEHOLDER

    @property
    def credit(self) -> str:
        """Подпись для фото со свободной лицензией: «автор, CC BY 2.0»."""
        if self.source != ImageSource.STOCK:
            return ""
        return ", ".join(x for x in (self.author, self.license) if x)


class ImageGenerationLog(models.Model):
    """Каждое обращение к платному API — для счётчика расходов за месяц."""

    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, related_name="+")
    grade = models.ForeignKey(Grade, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    provider = models.CharField(_("провайдер"), max_length=30)
    success = models.BooleanField(_("успешно"), default=False)
    error = models.TextField(_("ошибка"), blank=True)
    created_at = models.DateTimeField(_("когда"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = _("запрос генерации")
        verbose_name_plural = _("журнал генерации картинок")
        ordering = ["-created_at"]
