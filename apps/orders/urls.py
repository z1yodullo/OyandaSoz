from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("orders/", views.order_list, name="list"),
    path("orders/new/", views.order_create, name="create"),
    path("orders/<int:pk>/", views.order_detail, name="detail"),
    path("orders/<int:pk>/cancel/", views.order_cancel, name="cancel"),
    path("dealer/orders/", views.dealer_order_list, name="dealer_list"),
    path("dealer/orders/<int:pk>/", views.dealer_order_detail, name="dealer_detail"),
]
