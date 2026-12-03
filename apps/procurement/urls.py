from django.urls import path

from . import views

app_name = "procurement"

urlpatterns = [
    path("demands/", views.demand_list, name="list"),
    path("demands/new/", views.demand_create, name="create"),
    path("demands/draft/", views.demand_draft, name="draft"),
    path("demands/<int:pk>/", views.demand_detail, name="detail"),
    path("demands/<int:pk>/close/", views.demand_close, name="close"),
    path("dealer/demands/", views.dealer_demand_list, name="dealer_list"),
    path("dealer/demands/<int:pk>/", views.dealer_demand_detail, name="dealer_detail"),
    path("dealer/offers/<int:pk>/withdraw/", views.dealer_offer_withdraw, name="dealer_withdraw"),
]
