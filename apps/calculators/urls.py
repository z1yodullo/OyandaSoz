from django.urls import path

from . import views

app_name = "calculators"

urlpatterns = [
    path("calculators/", views.calculator_list, name="list"),
    path("calculators/<slug:slug>/", views.calculator_detail, name="detail"),
    path("calculators/<slug:slug>/to-draft/", views.calculator_to_draft, name="to_draft"),
]
