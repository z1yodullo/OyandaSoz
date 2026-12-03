from django.urls import path

from . import views

app_name = "ratings"

urlpatterns = [
    path("dealer/level/", views.dealer_level, name="dealer_level"),
    path("dealer/reviews/", views.dealer_reviews, name="dealer_reviews"),
    path("orders/<int:pk>/review/", views.review_order, name="review_order"),
    path("dealer/reviews/<int:pk>/dispute/", views.dispute_review, name="dispute_review"),
    path("dealer/orders/<int:pk>/dispute/", views.dispute_cancel, name="dispute_cancel"),
]
