"""Кабинет дилера: карточка из справочника, «Всё актуально», права, фото, предложения."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict
from PIL import Image

from apps.catalog.models import CatalogSuggestion
from apps.listings.forms import ListingForm
from apps.listings.models import Listing, ListingPhoto
from apps.notifications.models import Notification

from .factories import (
    DistrictFactory,
    GradeFactory,
    ListingFactory,
    ProductFactory,
    StaffFactory,
    image_file,
    verified_dealer_profile,
)

pytestmark = pytest.mark.django_db


def _data(product, grade=None, **extra):
    data = {
        "category": product.category_id,
        "product": product.pk,
        "grade": grade.pk if grade else "",
        "price": "55.50",
        "min_batch": "10",
        "warehouse_address": "Душанбе, Айни 5",
        "district": DistrictFactory(name="Сино").pk,
        "is_active": "on",
    }
    data.update(extra)
    return data


def _form(dealer, data, files=None, instance=None):
    return ListingForm(data, MultiValueDict(files or {}), instance=instance or Listing(), dealer=dealer)


# --- Форма ----------------------------------------------------------------------------


def test_grade_required_when_product_has_grades():
    dealer = verified_dealer_profile()
    grade = GradeFactory()
    form = _form(dealer, _data(grade.product))
    assert not form.is_valid()
    assert "grade" in form.errors


def test_product_without_grades_is_ok():
    dealer = verified_dealer_profile()
    form = _form(dealer, _data(ProductFactory()))
    assert form.is_valid(), form.errors


def test_grade_from_other_product_rejected():
    dealer = verified_dealer_profile()
    grade = GradeFactory()
    foreign = GradeFactory()
    form = _form(dealer, _data(grade.product, grade=foreign))
    assert not form.is_valid()
    assert "grade" in form.errors


def test_product_from_other_category_rejected():
    dealer = verified_dealer_profile()
    product = ProductFactory()
    data = _data(product, category=ProductFactory().category_id)
    assert not _form(dealer, data).is_valid()


def test_photos_must_be_images():
    dealer = verified_dealer_profile()
    from django.core.files.uploadedfile import SimpleUploadedFile

    form = _form(dealer, _data(ProductFactory()), {"photos": [SimpleUploadedFile("x.pdf", b"%PDF-1.4")]})
    assert not form.is_valid()
    assert "photos" in form.errors


# --- Вьюхи кабинета ---------------------------------------------------------------------


def test_dealer_creates_listing_with_photo(client, django_capture_on_commit_callbacks):
    dealer = verified_dealer_profile()
    grade = GradeFactory()
    client.force_login(dealer.user)
    data = _data(grade.product, grade=grade)
    data["photos"] = [image_file("big.jpg", size=(3000, 2000))]
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("listings:dealer_create"), data)
    assert response.status_code == 302

    listing = Listing.objects.get(dealer=dealer)
    assert listing.price == Decimal("55.50")
    assert listing.grade == grade
    assert Listing.objects.visible().filter(pk=listing.pk).exists()

    # фото сжато в фоне: не больше 1600 px + миниатюра
    photo = listing.photos.get()
    assert photo.is_processed
    with Image.open(photo.image.path) as img:
        assert max(img.size) == 1600
    with Image.open(photo.thumbnail.path) as thumb:
        assert max(thumb.size) == 480


def test_new_listing_prefills_warehouse_from_profile(client):
    dealer = verified_dealer_profile()
    dealer.warehouse_address = "Склад на Борбад 10"
    dealer.save()
    client.force_login(dealer.user)
    response = client.get(reverse("listings:dealer_create"))
    assert response.context["form"].initial["warehouse_address"] == "Склад на Борбад 10"


def test_editing_listing_confirms_price(client):
    listing = ListingFactory(confirmed_at=timezone.now() - timedelta(days=6), stale_notified_at=timezone.now())
    client.force_login(listing.dealer.user)
    data = _data(listing.product, price="60")
    response = client.post(reverse("listings:dealer_edit", args=[listing.pk]), data)
    assert response.status_code == 302
    listing.refresh_from_db()
    assert listing.price == Decimal("60")
    assert listing.stale_notified_at is None
    assert listing.confirmed_at > timezone.now() - timedelta(minutes=1)


def test_confirm_button_htmx_returns_row(client):
    listing = ListingFactory(confirmed_at=timezone.now() - timedelta(days=6))
    client.force_login(listing.dealer.user)
    response = client.post(reverse("listings:dealer_confirm", args=[listing.pk]), HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert f'id="listing-{listing.pk}"' in response.content.decode()
    listing.refresh_from_db()
    assert not listing.is_stale


def test_confirm_all(client):
    dealer = verified_dealer_profile()
    old = timezone.now() - timedelta(days=6)
    a = ListingFactory(dealer=dealer, confirmed_at=old)
    b = ListingFactory(dealer=dealer, confirmed_at=old)
    client.force_login(dealer.user)
    client.post(reverse("listings:dealer_confirm_all"))
    for item in (a, b):
        item.refresh_from_db()
        assert not item.is_stale


@pytest.mark.parametrize("name", ["dealer_edit", "dealer_delete", "dealer_confirm"])
def test_dealer_cannot_touch_foreign_listing(client, name):
    foreign = ListingFactory()
    old = foreign.confirmed_at
    client.force_login(verified_dealer_profile().user)
    url = reverse(f"listings:{name}", args=[foreign.pk])
    assert client.post(url).status_code == 404
    foreign.refresh_from_db()
    assert foreign.confirmed_at == old


def test_dealer_cannot_delete_foreign_photo(client):
    photo = ListingPhoto.objects.create(listing=ListingFactory(), image=image_file(), is_processed=True)
    client.force_login(verified_dealer_profile().user)
    assert client.post(reverse("listings:dealer_photo_delete", args=[photo.pk])).status_code == 404
    assert ListingPhoto.objects.filter(pk=photo.pk).exists()


@pytest.mark.parametrize("name", ["dealer_list", "dealer_create"])
def test_supplier_cannot_open_dealer_cabinet(client, supplier, name):
    client.force_login(supplier)
    assert client.get(reverse(f"listings:{name}")).status_code == 403


def test_unverified_dealer_listing_not_in_catalog(client, dealer):
    client.force_login(dealer)
    product = ProductFactory()
    client.post(reverse("listings:dealer_create"), _data(product))
    listing = Listing.objects.get(dealer=dealer.dealer_profile)
    assert not Listing.objects.visible().filter(pk=listing.pk).exists()
    page = client.get(reverse("listings:dealer_list")).content.decode()
    assert "Ждёт верификации дилера" in page


# --- Предложения в справочник ----------------------------------------------------------------


def test_suggestion_notifies_team(client, moderator, manager):
    staff = moderator  # уведомление — тем, кто ведёт справочник
    dealer = verified_dealer_profile()
    product = ProductFactory()
    client.force_login(dealer.user)
    response = client.post(
        reverse("catalog:suggestions"),
        {"category": product.category_id, "product": product.pk, "proposed_grade": "М600"},
    )
    assert response.status_code == 302
    assert CatalogSuggestion.objects.filter(author=dealer.user, proposed_grade="М600").exists()
    assert Notification.objects.filter(recipient=staff).exists()
    assert not Notification.objects.filter(recipient=manager).exists()


def test_suggestion_needs_product_or_name(client):
    dealer = verified_dealer_profile()
    client.force_login(dealer.user)
    response = client.post(reverse("catalog:suggestions"), {"category": ProductFactory().category_id})
    assert response.status_code == 200
    assert "proposed_product" in response.context["form"].errors
