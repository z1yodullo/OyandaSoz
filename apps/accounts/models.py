"""
Пользователи, роли, профили и верификация.

- `User` — вход по email, без username. Роль: снабженец или дилер.
  Сотрудники нашей команды (админы и менеджеры) — это `is_staff=True`, роль им не нужна.
- `SupplierProfile` / `DealerProfile` — профиль под роль, создаётся автоматически
  при сохранении пользователя с ролью (см. signals.py).
- `VerificationDocument` — файлы документов в приватном хранилище.
"""

import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.storage import get_private_storage
from apps.core.validators import inn_validator, phone_validator, validate_document_file

from .managers import UserManager
from apps.ratings.models import DealerLevel

from .verification import AutoCheckStatus


class Role(models.TextChoices):
    SUPPLIER = "supplier", _("Снабженец")
    DEALER = "dealer", _("Дилер")


class VerificationStatus(models.TextChoices):
    NOT_SUBMITTED = "not_submitted", _("Не отправлено")
    PENDING = "pending", _("На проверке")
    APPROVED = "approved", _("Подтверждено")
    REJECTED = "rejected", _("Отклонено")


class Theme(models.TextChoices):
    """Тема оформления. Значения совпадают с ключом localStorage «theme» админки Django."""

    AUTO = "auto", _("как в системе")
    LIGHT = "light", _("светлая")
    DARK = "dark", _("тёмная")


class User(AbstractUser):
    username = None
    email = models.EmailField(_("email"), unique=True)
    phone = models.CharField(
        _("телефон"),
        max_length=32,
        blank=True,
        validators=[phone_validator],
        help_text=_("Для связи с вами. Не публикуется на сайте."),
    )
    role = models.CharField(_("роль"), max_length=16, choices=Role.choices, blank=True)
    theme = models.CharField(_("тема оформления"), max_length=8, choices=Theme.choices, default=Theme.AUTO)
    # Блокировка (is_active=False): причину видит сам пользователь при попытке входа
    blocked_reason = models.TextField(_("причина блокировки"), blank=True)
    blocked_at = models.DateTimeField(_("заблокирован"), null=True, blank=True)
    blocked_by = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name=_("кто заблокировал")
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        verbose_name = _("пользователь")
        verbose_name_plural = _("пользователи")

    def __str__(self):
        full_name = self.get_full_name()
        return f"{full_name} <{self.email}>" if full_name else self.email

    @property
    def is_supplier(self) -> bool:
        return self.role == Role.SUPPLIER

    @property
    def is_dealer(self) -> bool:
        return self.role == Role.DEALER

    @property
    def profile(self):
        """Профиль под роль пользователя или None."""
        if self.is_supplier:
            return getattr(self, "supplier_profile", None)
        if self.is_dealer:
            return getattr(self, "dealer_profile", None)
        return None


class VerifiableProfile(models.Model):
    """Общие поля и переходы статуса верификации для профилей снабженца и дилера."""

    verification_status = models.CharField(
        _("статус верификации"),
        max_length=16,
        choices=VerificationStatus.choices,
        default=VerificationStatus.NOT_SUBMITTED,
        db_index=True,
    )
    rejection_reason = models.TextField(_("причина отклонения"), blank=True)
    submitted_at = models.DateTimeField(_("отправлено на проверку"), null=True, blank=True)
    reviewed_at = models.DateTimeField(_("проверено"), null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("кто проверил"),
    )
    # Результат онлайн-проверки (см. verification.py). Подсказка админу, не решение.
    auto_check_status = models.CharField(
        _("онлайн-проверка"), max_length=16, choices=AutoCheckStatus.choices, blank=True
    )
    auto_check_message = models.TextField(_("результат онлайн-проверки"), blank=True)
    auto_checked_at = models.DateTimeField(_("онлайн-проверка выполнена"), null=True, blank=True)
    created_at = models.DateTimeField(_("создано"), auto_now_add=True)
    updated_at = models.DateTimeField(_("изменено"), auto_now=True)

    class Meta:
        abstract = True

    @property
    def is_verified(self) -> bool:
        return self.verification_status == VerificationStatus.APPROVED

    @property
    def can_submit(self) -> bool:
        """Отправить документы можно, если ещё не отправляли или получили отказ."""
        return self.verification_status in (
            VerificationStatus.NOT_SUBMITTED,
            VerificationStatus.REJECTED,
        )


class SupplierProfile(VerifiableProfile):
    class WorkType(models.TextChoices):
        COMPANY = "company", _("Работаю на фирму")
        PRIVATE = "private", _("Частный проект")

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="supplier_profile",
        verbose_name=_("пользователь"),
    )
    work_type = models.CharField(
        _("тип работы"), max_length=16, choices=WorkType.choices, blank=True
    )
    company_name = models.CharField(_("название фирмы"), max_length=200, blank=True)
    company_inn = models.CharField(
        _("ИНН фирмы"), max_length=12, blank=True, validators=[inn_validator]
    )
    company_address = models.CharField(_("адрес фирмы"), max_length=300, blank=True)

    # Паспорт (вводит снабженец при верификации)
    passport_full_name = models.CharField(_("ФИО по паспорту"), max_length=200, blank=True)
    passport_number = models.CharField(_("номер паспорта"), max_length=20, blank=True)
    passport_expires_at = models.DateField(
        _("паспорт действителен до"), null=True, blank=True, db_index=True
    )

    # Чек-лист админа (см. verification.SUPPLIER_CHECKLIST)
    check_photo_clear = models.BooleanField(_("фото чёткое"), default=False)
    check_face_match = models.BooleanField(_("лицо совпадает"), default=False)
    check_name_match = models.BooleanField(_("ФИО совпадает с профилем"), default=False)
    check_passport_valid = models.BooleanField(_("паспорт не просрочен"), default=False)

    class Meta:
        verbose_name = _("профиль снабженца")
        verbose_name_plural = _("профили снабженцев")

    def __str__(self):
        return str(self.user)


class DealerProfile(VerifiableProfile):
    class LegalForm(models.TextChoices):
        IP = "ip", _("ИП (индивидуальный предприниматель)")
        OOO = "ooo", _("ООО")

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="dealer_profile",
        verbose_name=_("пользователь"),
    )
    legal_form = models.CharField(
        _("форма регистрации"), max_length=8, choices=LegalForm.choices, blank=True
    )
    company_name = models.CharField(_("название компании"), max_length=200, blank=True)
    inn = models.CharField(_("ИНН"), max_length=12, blank=True, validators=[inn_validator])
    warehouse_address = models.CharField(_("адрес склада"), max_length=300, blank=True)
    district = models.ForeignKey(
        "core.District",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="dealers",
        verbose_name=_("район склада"),
    )
    # Значок «✅ Проверенный дилер» — после выезда нашего сотрудника на склад
    is_trusted = models.BooleanField(_("проверенный дилер"), default=False, db_index=True)
    trusted_at = models.DateTimeField(_("значок выдан"), null=True, blank=True)
    trusted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("кто выдал значок"),
    )

    # Чек-лист проверки документов (см. verification.DEALER_CHECKLIST)
    check_company_name_match = models.BooleanField(_("название совпадает с анкетой"), default=False)
    check_inn_match = models.BooleanField(_("ИНН совпадает с анкетой"), default=False)

    # Чек-лист выезда на склад (см. verification.WAREHOUSE_VISIT_CHECKLIST) — для значка
    visit_address_ok = models.BooleanField(_("склад по указанному адресу"), default=False)
    visit_photos_ok = models.BooleanField(_("склад соответствует фото"), default=False)
    visit_stock_ok = models.BooleanField(_("товар соответствует карточкам"), default=False)
    visit_contact_ok = models.BooleanField(_("представитель подтвердил данные"), default=False)
    visited_at = models.DateField(_("дата выезда на склад"), null=True, blank=True)
    visit_notes = models.TextField(_("заметки по выезду"), blank=True)

    # Рейтинг и уровень (считает apps.ratings.scoring; хранится для показа и сортировки)
    level = models.CharField(_("уровень"), max_length=16, choices=DealerLevel.choices, default=DealerLevel.NEWCOMER,
                             db_index=True)
    trust_score = models.PositiveSmallIntegerField(_("trust score"), default=0, db_index=True)
    rating_avg = models.DecimalField(_("средняя оценка качества"), max_digits=3, decimal_places=2, null=True, blank=True)
    rating_count = models.PositiveIntegerField(_("число оценок"), default=0)
    rating_bayes = models.DecimalField(_("рейтинг (байесовский)"), max_digits=3, decimal_places=2, null=True, blank=True)
    completed_orders = models.PositiveIntegerField(_("завершённых заказов"), default=0)
    level_changed_at = models.DateTimeField(_("уровень изменён"), null=True, blank=True)
    score_updated_at = models.DateTimeField(_("показатели пересчитаны"), null=True, blank=True)
    # заморозка суперадмином: уровень зафиксирован, автоматически не меняется
    level_frozen = models.BooleanField(_("уровень заморожен"), default=False)
    frozen_reason = models.TextField(_("причина заморозки"), blank=True)
    frozen_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name=_("кто заморозил"),
    )
    frozen_at = models.DateTimeField(_("заморожен"), null=True, blank=True)

    class Meta:
        verbose_name = _("профиль дилера")
        verbose_name_plural = _("профили дилеров")

    def __str__(self):
        return self.company_name or str(self.user)


def verification_upload_to(instance, filename):
    """verification/<id пользователя>/<тип>/<uuid>.<расширение> — без исходного имени файла."""
    ext = Path(filename).suffix.lower()
    return f"verification/{instance.user_id}/{instance.doc_type}/{uuid.uuid4().hex}{ext}"


class VerificationDocument(models.Model):
    class DocType(models.TextChoices):
        PASSPORT = "passport", _("Паспорт (разворот)")
        PASSPORT_SELFIE = "passport_selfie", _("Селфи с паспортом")
        INN_CERTIFICATE = "inn_certificate", _("Свидетельство ИНН")
        REGISTRATION_CERTIFICATE = "registration_certificate", _("Свидетельство о регистрации")
        WAREHOUSE_PHOTO = "warehouse_photo", _("Фото склада")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="verification_documents",
        verbose_name=_("пользователь"),
    )
    doc_type = models.CharField(_("тип документа"), max_length=32, choices=DocType.choices)
    file = models.FileField(
        _("файл"),
        storage=get_private_storage,
        upload_to=verification_upload_to,
        validators=[validate_document_file],
        max_length=300,
    )
    original_name = models.CharField(_("исходное имя файла"), max_length=255, blank=True)
    uploaded_at = models.DateTimeField(_("загружено"), auto_now_add=True)

    class Meta:
        verbose_name = _("документ верификации")
        verbose_name_plural = _("документы верификации")
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.get_doc_type_display()} — {self.user}"

    @property
    def is_image(self) -> bool:
        return Path(self.file.name).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
