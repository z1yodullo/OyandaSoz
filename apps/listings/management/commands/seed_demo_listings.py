"""
Демо-данные для ручной проверки каталога (только при DEBUG=True).

Создаёт двух подтверждённых дилеров (один — «Проверенный») и по несколько товаров
из справочника, в том числе один «устаревший» (6 дней) и один скрытый (8 дней),
и подтверждённого снабженца — для проверки заявок и заказов.
"""

import random
from datetime import timedelta
from decimal import Decimal

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.models import Role, User, VerificationStatus
from apps.catalog.models import Product
from apps.core.models import District
from apps.listings.models import Listing

DEMO_PASSWORD = "demo-pass-123"
SUPPLIER_EMAIL = "demo-supplier@example.com"
DEALERS = [
    ("demo-dealer1@example.com", "Демо Стройсклад", "ул. Айни 45", True),
    ("demo-dealer2@example.com", "Демо Металл", "пр. Рудаки 120", False),
]


def mark_email_verified(user):
    """Демо-адреса @example.com не получают писем — сразу считаем почту подтверждённой, чтобы войти по паролю."""
    EmailAddress.objects.update_or_create(
        user=user, email=user.email, defaults={"verified": True, "primary": True}
    )


class Command(BaseCommand):
    help = "Создаёт демо-дилеров и товары (только для разработки)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Демо-данные создаются только при DEBUG=True.")
        districts = list(District.objects.all())
        products = list(Product.objects.filter(is_active=True).prefetch_related("grades"))
        if not products:
            raise CommandError("Справочник пуст: сначала python manage.py seed_initial_data")

        rnd = random.Random(42)
        now = timezone.now()
        for email, company, address, trusted in DEALERS:
            user, created = User.objects.get_or_create(
                email=email, defaults={"role": Role.DEALER, "first_name": "Демо"}
            )
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            mark_email_verified(user)
            profile = user.dealer_profile
            profile.company_name = company
            profile.warehouse_address = f"Душанбе, {address}"
            profile.district = rnd.choice(districts) if districts else None
            profile.verification_status = VerificationStatus.APPROVED
            profile.is_trusted = trusted
            profile.save()
            if profile.listings.exists():
                continue
            for i, product in enumerate(rnd.sample(products, min(12, len(products)))):
                grades = list(product.grades.all())
                age = {0: 6, 1: 8}.get(i, rnd.randint(0, 3))  # один «устаревший», один скрытый
                Listing.objects.create(
                    dealer=profile,
                    product=product,
                    grade=rnd.choice(grades) if grades else None,
                    price=Decimal(rnd.randint(30, 3000)),
                    stock_quantity=Decimal(rnd.randint(10, 500)),
                    min_batch=Decimal(rnd.choice([1, 5, 10])),
                    description="Демо-товар для проверки каталога.",
                    district=profile.district,
                    warehouse_address=profile.warehouse_address,
                    confirmed_at=now - timedelta(days=age),
                )
        supplier, created = User.objects.get_or_create(
            email=SUPPLIER_EMAIL, defaults={"role": Role.SUPPLIER, "first_name": "Демо", "last_name": "Снабженец"}
        )
        if created:
            supplier.set_password(DEMO_PASSWORD)
            supplier.save()
        mark_email_verified(supplier)
        sp = supplier.supplier_profile
        sp.work_type = sp.WorkType.COMPANY
        sp.company_name = "Демо Стройка"
        sp.company_address = "Душанбе, ул. Шотемура 20"
        sp.verification_status = VerificationStatus.APPROVED
        sp.save()

        self.stdout.write(
            self.style.SUCCESS(
                f"Готово. Дилеры: {', '.join(d[0] for d in DEALERS)}; снабженец: {SUPPLIER_EMAIL}; "
                f"пароль {DEMO_PASSWORD}"
            )
        )
