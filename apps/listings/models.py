"""
Товар дилера (карточка) и его фотографии.

Правило актуальности цен:
- `confirmed_at` — дата последнего подтверждения цены (кнопка «Всё актуально» или правка карточки);
- 5 дней без подтверждения — пометка «Цена может быть неактуальной» (+ уведомление дилеру);
- 7 дней — карточка не показывается в каталоге и поиске.
Видимость считается прямо в запросе (`Listing.objects.visible()`), периодическая задача
только ставит отметки об отправленных уведомлениях (`stale_notified_at`, `hidden_notified_at`).
"""

import uuid
from decimal import Decimal
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import BooleanField, Case, Q, Value, When
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import VerificationStatus
from apps.catalog.pricing import client_price, client_price_expression
from apps.core.validators import validate_image_file

MONEY = {"max_digits": 12, "decimal_places": 2}


def stale_cutoff():
    """Подтверждённые раньше этого момента — «цена может быть неактуальной»."""
    return timezone.now() - timedelta(days=settings.LISTING_STALE_AFTER_DAYS)


def hide_cutoff():
    """Подтверждённые раньше этого момента — скрыты из каталога."""
    return timezone.now() - timedelta(days=settings.LISTING_HIDE_AFTER_DAYS)


class ListingQuerySet(models.QuerySet):
    def published(self):
        """
        Опубликованные без учёта свежести: карточка активна, дилер подтверждён и активен,
        позиция справочника активна.
        """
        return self.filter(
            is_active=True,
            dealer__verification_status=VerificationStatus.APPROVED,
            dealer__user__is_active=True,
            product__is_active=True,
            product__category__is_active=True,
        ).filter(Q(grade__isnull=True) | Q(grade__is_active=True))

    def visible(self):
        """То, что видят покупатели в каталоге и поиске: опубликовано и подтверждено < 7 дней назад."""
        return self.published().filter(confirmed_at__gt=hide_cutoff())

    def with_client_price(self):
        """Аннотация `client_price_value` — НАША цена (цена дилера + наценка)."""
        return self.annotate(client_price_value=client_price_expression())

    def with_staleness(self):
        """Аннотация `is_stale_value` — цена может быть неактуальной (5+ дней без подтверждения)."""
        return self.annotate(
            is_stale_value=Case(
                When(confirmed_at__lte=stale_cutoff(), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
        )

    def for_catalog(self):
        return (
            self.visible()
            .with_client_price()
            .with_staleness()
            .select_related("product__category", "product__unit", "grade", "dealer", "district")
            .prefetch_related("photos", "product__catalog_images")
        )


class Listing(models.Model):
    dealer = models.ForeignKey(
        "accounts.DealerProfile",
        on_delete=models.CASCADE,
        related_name="listings",
        verbose_name=_("дилер"),
    )
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="listings", verbose_name=_("товар")
    )
    grade = models.ForeignKey(
        "catalog.Grade",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="listings",
        verbose_name=_("марка / сорт"),
    )
    # ЦЕНА ДИЛЕРА. Снабженцу не показывать — только client_price (с наценкой).
    price = models.DecimalField(
        _("цена дилера за единицу"), validators=[MinValueValidator(Decimal("0.01"))], **MONEY
    )
    stock_quantity = models.DecimalField(
        _("в наличии"),
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text=_("Сколько единиц есть на складе. Пусто — уточняется."),
        **MONEY,
    )
    min_batch = models.DecimalField(
        _("минимальная партия"), default=1, validators=[MinValueValidator(Decimal("0.01"))], **MONEY
    )
    description = models.TextField(_("описание"), blank=True)
    district = models.ForeignKey(
        "core.District",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="listings",
        verbose_name=_("район"),
    )
    warehouse_address = models.CharField(_("адрес склада"), max_length=300)
    is_active = models.BooleanField(
        _("опубликован"), default=True, help_text=_("Снимите галочку, чтобы временно скрыть товар.")
    )

    confirmed_at = models.DateTimeField(_("цена подтверждена"), default=timezone.now, db_index=True)
    stale_notified_at = models.DateTimeField(_("уведомление о 5 днях"), null=True, blank=True)
    hidden_notified_at = models.DateTimeField(_("уведомление о скрытии"), null=True, blank=True)

    search_vector = SearchVectorField(null=True, editable=False)
    created_at = models.DateTimeField(_("создано"), auto_now_add=True)
    updated_at = models.DateTimeField(_("изменено"), auto_now=True)

    objects = ListingQuerySet.as_manager()

    class Meta:
        verbose_name = _("товар дилера")
        verbose_name_plural = _("товары дилеров")
        ordering = ["-confirmed_at"]
        indexes = [
            GinIndex(fields=["search_vector"], name="listing_search_gin"),
            models.Index(fields=["product", "grade"], name="listing_product_grade"),
        ]

    def __str__(self):
        return f"{self.title} — {self.dealer}"

    @property
    def title(self) -> str:
        return f"{self.product.name} {self.grade.name}" if self.grade_id else self.product.name

    @property
    def client_price(self):
        """НАША цена за единицу. Берётся из аннотации, если она есть."""
        annotated = getattr(self, "client_price_value", None)
        if annotated is not None:
            return annotated
        return client_price(self.price, self.product.category)

    @property
    def is_stale(self) -> bool:
        annotated = getattr(self, "is_stale_value", None)
        if annotated is not None:
            return annotated
        return self.confirmed_at <= stale_cutoff()

    @property
    def is_expired(self) -> bool:
        """7+ дней без подтверждения — скрыт из каталога."""
        return self.confirmed_at <= hide_cutoff()

    @property
    def display_image(self):
        """Что показать: фото дилера > картинка-пример справочника > заглушка (apps/catalog/images.py)."""
        from apps.catalog.images import choose_image

        return choose_image(self)

    @property
    def main_photo(self):
        photos = list(self.photos.all())
        return photos[0] if photos else None

    def catalog_status(self):
        """Статус для кабинета дилера: (код, подпись)."""
        if not self.dealer.is_verified:
            return "unverified", _("Ждёт верификации дилера")
        if not self.is_active:
            return "inactive", _("Снят с публикации")
        if self.is_expired:
            return "expired", _("Скрыт: цена не подтверждена 7 дней")
        if self.is_stale:
            return "stale", _("Цена может быть неактуальной")
        return "active", _("В каталоге")


def listing_photo_upload_to(instance, filename):
    ext = Path(filename).suffix.lower()
    return f"listings/{instance.listing_id}/{uuid.uuid4().hex}{ext}"


class ListingPhoto(models.Model):
    listing = models.ForeignKey(
        Listing, on_delete=models.CASCADE, related_name="photos", verbose_name=_("товар")
    )
    image = models.ImageField(
        _("фото"), upload_to=listing_photo_upload_to, validators=[validate_image_file], max_length=300
    )
    thumbnail = models.ImageField(_("миниатюра"), upload_to="listings/thumbs/", blank=True, max_length=300)
    order = models.PositiveSmallIntegerField(_("порядок"), default=0)
    is_processed = models.BooleanField(_("сжато"), default=False)
    created_at = models.DateTimeField(_("загружено"), auto_now_add=True)

    class Meta:
        verbose_name = _("фото товара")
        verbose_name_plural = _("фото товаров")
        ordering = ["order", "id"]

    def __str__(self):
        return f"Фото #{self.pk} — {self.listing_id}"

    @property
    def thumb_url(self):
        return (self.thumbnail or self.image).url


class PriceChangeReason(models.TextChoices):
    CREATED = "created", _("Новый товар")
    PRICE = "price", _("Изменена цена")
    MARKUP = "markup", _("Изменена наценка")


class PriceChange(models.Model):
    """
    История цены товара дилера: каждое изменение цены (и наценки) — запись. Хранит и цену дилера, и НАШУ цену на
    тот момент (наценка могла потом поменяться). Снабженцу показывается только `client_price`.
    """

    listing = models.ForeignKey(Listing, on_delete=models.CASCADE, related_name="price_changes",
                                verbose_name=_("товар"))
    old_price = models.DecimalField(_("старая цена дилера"), max_digits=12, decimal_places=2, null=True, blank=True)
    new_price = models.DecimalField(_("новая цена дилера"), max_digits=12, decimal_places=2)
    client_price = models.DecimalField(_("наша цена"), max_digits=12, decimal_places=2)
    markup_percent = models.DecimalField(_("наценка, %"), max_digits=5, decimal_places=2)
    reason = models.CharField(_("причина"), max_length=10, choices=PriceChangeReason.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+", verbose_name=_("кто изменил"))
    changed_at = models.DateTimeField(_("когда"), default=timezone.now, db_index=True)

    class Meta:
        verbose_name = _("изменение цены")
        verbose_name_plural = _("история цен")
        ordering = ["changed_at", "pk"]
        indexes = [models.Index(fields=["listing", "changed_at"], name="price_change_listing_at")]

    def __str__(self):
        return f"{self.listing_id}: {self.old_price} → {self.new_price}"

    @property
    def change_percent(self):
        if not self.old_price:
            return None
        return (self.new_price - self.old_price) / self.old_price * 100


class RankingSettings(models.Model):
    """
    Веса формулы подбора дилеров (`listings.ranking`), правит суперадмин в «Настройках». Вес — доля в итоговой
    оценке; сумма не обязана быть 100 (оценка нормируется на сумму весов).
    """

    weight_price = models.PositiveSmallIntegerField(_("цена"), default=40)
    weight_trust = models.PositiveSmallIntegerField(_("надёжность (trust score)"), default=20)
    weight_rating = models.PositiveSmallIntegerField(_("рейтинг покупателей"), default=15)
    weight_level = models.PositiveSmallIntegerField(_("уровень дилера"), default=5)
    weight_volume = models.PositiveSmallIntegerField(_("есть нужный объём"), default=10)
    weight_freshness = models.PositiveSmallIntegerField(_("свежесть цены"), default=5)
    weight_cancels = models.PositiveSmallIntegerField(_("мало отмен по вине дилера"), default=5)
    updated_at = models.DateTimeField(_("изменено"), auto_now=True)

    class Meta:
        verbose_name = _("веса подбора дилеров")
        verbose_name_plural = _("веса подбора дилеров")

    def __str__(self):
        return str(self._meta.verbose_name)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "RankingSettings":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj
