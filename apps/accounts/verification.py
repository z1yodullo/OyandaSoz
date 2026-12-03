"""
Проверка документов: чек-листы админа и точка подключения онлайн-проверок.

Сейчас онлайн-проверки через госсервисы нет — работает `ManualVerificationProvider`,
который честно отвечает «сверьте вручную». Когда появится API (например, реестр ИНН
или проверка паспорта), достаточно:

1. Написать наследника `VerificationProvider` с методами `check_supplier` / `check_dealer`.
2. Указать путь к нему в настройке `VERIFICATION_PROVIDER` (переменная окружения).

Результат проверки сохраняется в профиле (`auto_check_*`) и показывается админу.
Это подсказка, а не решение: подтверждает верификацию всегда человек по чек-листу.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.db import models
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _


class AutoCheckStatus(models.TextChoices):
    NOT_RUN = "", _("Не запускалась")
    MANUAL = "manual", _("Онлайн-проверка не подключена")
    PASSED = "passed", _("Пройдена")
    FAILED = "failed", _("Найдены расхождения")
    ERROR = "error", _("Ошибка сервиса")


@dataclass
class CheckResult:
    """Ответ провайдера онлайн-проверки."""

    status: str
    message: str = ""
    raw: dict = field(default_factory=dict)  # сырой ответ сервиса — для разбора спорных случаев


# --- Чек-листы ручной проверки ---------------------------------------------------------
# (имя поля модели, подпись). Поля — BooleanField в профилях, см. models.py.

SUPPLIER_CHECKLIST = [
    ("check_photo_clear", _("Фото чёткое")),
    ("check_face_match", _("Лицо на селфи совпадает с паспортом")),
    ("check_name_match", _("ФИО совпадает с профилем")),
    ("check_passport_valid", _("Паспорт не просрочен")),
]

DEALER_CHECKLIST = [
    ("check_company_name_match", _("Название в свидетельстве совпадает с анкетой")),
    ("check_inn_match", _("ИНН в свидетельстве совпадает с анкетой")),
]

# Выезд на склад — отдельный чек-лист, нужен для значка «Проверенный дилер»
WAREHOUSE_VISIT_CHECKLIST = [
    ("visit_address_ok", _("Склад находится по указанному адресу")),
    ("visit_photos_ok", _("Склад соответствует фотографиям")),
    ("visit_stock_ok", _("Товар в наличии соответствует карточкам на сайте")),
    ("visit_contact_ok", _("Представитель дилера на месте подтвердил данные")),
]


def checklist_for(profile) -> list[tuple[str, str]]:
    """Чек-лист проверки документов для профиля снабженца или дилера."""
    from .models import DealerProfile

    return DEALER_CHECKLIST if isinstance(profile, DealerProfile) else SUPPLIER_CHECKLIST


def missing_items(obj, checklist) -> list[str]:
    """Подписи неотмеченных пунктов чек-листа."""
    return [str(label) for name, label in checklist if not getattr(obj, name)]


# --- Провайдеры онлайн-проверки ---------------------------------------------------------


class VerificationProvider:
    """
    Базовый класс онлайн-проверки. Методы не должны бросать исключения наружу:
    при сбое сервиса возвращайте `CheckResult(AutoCheckStatus.ERROR, ...)`.
    """

    name = "base"

    def check_supplier(self, profile) -> CheckResult:
        """Проверка паспорта снабженца (ФИО, номер, срок действия)."""
        raise NotImplementedError

    def check_dealer(self, profile) -> CheckResult:
        """Проверка дилера (название и ИНН по реестру)."""
        raise NotImplementedError

    def check(self, profile) -> CheckResult:
        from .models import DealerProfile

        if isinstance(profile, DealerProfile):
            return self.check_dealer(profile)
        return self.check_supplier(profile)


class ManualVerificationProvider(VerificationProvider):
    """Онлайн-проверки нет: всё сверяет администратор по чек-листу."""

    name = "manual"

    def _manual(self) -> CheckResult:
        return CheckResult(
            AutoCheckStatus.MANUAL,
            str(_("Онлайн-проверка через госсервисы не подключена — сверьте документы вручную.")),
        )

    def check_supplier(self, profile) -> CheckResult:
        return self._manual()

    def check_dealer(self, profile) -> CheckResult:
        return self._manual()


def get_provider() -> VerificationProvider:
    """Провайдер из настройки VERIFICATION_PROVIDER (по умолчанию — ручная проверка)."""
    path = getattr(settings, "VERIFICATION_PROVIDER", "") or (
        "apps.accounts.verification.ManualVerificationProvider"
    )
    return import_string(path)()
