from django.urls import path

from . import views

app_name = "claims"

urlpatterns = [
    path("orders/<int:order_pk>/claim/", views.claim_create, name="create"),
    path("claims/", views.claim_list, name="list"),
    path("claims/<int:pk>/", views.claim_detail, name="detail"),
    path("claims/photos/<int:pk>/", views.claim_photo, name="photo"),
    path("dealer/claims/", views.dealer_claim_list, name="dealer_list"),
    path("dealer/claims/<int:pk>/", views.dealer_claim_detail, name="dealer_detail"),
]
