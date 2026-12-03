from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("catalog/htmx/products/", views.htmx_products, name="htmx_products"),
    path("catalog/htmx/grades/", views.htmx_grades, name="htmx_grades"),
    path("dealer/suggestions/", views.suggestions, name="suggestions"),
    path("catalog/placeholder/<int:product_id>.svg", views.placeholder, name="placeholder"),
]
