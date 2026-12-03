from django.urls import path

from . import views

app_name = "listings"

urlpatterns = [
    path("catalog/", views.catalog, name="catalog"),
    path("catalog/<int:pk>/", views.listing_detail, name="detail"),
    path("dealer/listings/", views.dealer_list, name="dealer_list"),
    path("dealer/listings/new/", views.dealer_create, name="dealer_create"),
    path("dealer/listings/<int:pk>/edit/", views.dealer_edit, name="dealer_edit"),
    path("dealer/listings/<int:pk>/delete/", views.dealer_delete, name="dealer_delete"),
    path("dealer/listings/<int:pk>/confirm/", views.dealer_confirm, name="dealer_confirm"),
    path("dealer/listings/confirm-all/", views.dealer_confirm_all, name="dealer_confirm_all"),
    path("dealer/photos/<int:pk>/delete/", views.dealer_photo_delete, name="dealer_photo_delete"),
]
