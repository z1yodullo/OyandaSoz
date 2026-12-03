"""Фабрики тестовых данных (factory-boy)."""

import io

import factory
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.accounts.models import Role, User, VerificationStatus
from apps.core.models import District

PASSWORD = "pass12345!"


class DistrictFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = District
        django_get_or_create = ("name",)

    name = factory.Sequence(lambda n: f"Район {n}")


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user{n}@example.com")
    first_name = "Тест"
    password = factory.django.Password(PASSWORD)


class SupplierFactory(UserFactory):
    role = Role.SUPPLIER


class DealerFactory(UserFactory):
    role = Role.DEALER


class StaffFactory(UserFactory):
    is_staff = True


def make_verified(user):
    """Помечает профиль пользователя как подтверждённый."""
    profile = user.profile
    profile.verification_status = VerificationStatus.APPROVED
    profile.save()
    return user


def image_file(name="photo.jpg", size=(20, 20)):
    """Настоящая маленькая JPEG-картинка для загрузки."""
    buf = io.BytesIO()
    Image.new("RGB", size, "orange").save(buf, format="JPEG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


def pdf_file(name="doc.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4\n%test\n", content_type="application/pdf")


# --- Справочник и товары дилеров -------------------------------------------------------

from decimal import Decimal  # noqa: E402

from apps.catalog.models import Category, Grade, Product, Unit  # noqa: E402
from apps.listings.models import Listing  # noqa: E402


class UnitFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Unit
        django_get_or_create = ("name",)

    name = "мешок"
    short_name = "мешок"


class CategoryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Category

    name = factory.Sequence(lambda n: f"Категория {n}")
    slug = factory.Sequence(lambda n: f"cat-{n}")


class ProductFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Product

    category = factory.SubFactory(CategoryFactory)
    name = factory.Sequence(lambda n: f"Товар {n}")
    unit = factory.SubFactory(UnitFactory)


class GradeFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Grade

    product = factory.SubFactory(ProductFactory)
    name = factory.Sequence(lambda n: f"М{n}00")


def verified_dealer_profile(trusted=False, **user_kwargs):
    """Подтверждённый дилер (его товары видны в каталоге)."""
    user = make_verified(DealerFactory(**user_kwargs))
    profile = user.dealer_profile
    if trusted:
        profile.is_trusted = True
        profile.save()
    return profile


class ListingFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Listing

    dealer = factory.LazyFunction(verified_dealer_profile)
    product = factory.SubFactory(ProductFactory)
    grade = None
    price = Decimal("100.00")
    warehouse_address = "Душанбе, ул. Тестовая 1"


# --- Заявки и заказы ------------------------------------------------------------------------

from apps.procurement.models import Demand  # noqa: E402


def verified_supplier(**kwargs):
    """Подтверждённый снабженец (может размещать заявки и заказы)."""
    return make_verified(SupplierFactory(**kwargs))


class DemandFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Demand

    supplier = factory.LazyFunction(lambda: verified_supplier().supplier_profile)
    product = factory.SubFactory(ProductFactory)
    grade = None
    quantity = Decimal("10")
