from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("onboarding/role/", views.onboarding_role, name="onboarding_role"),
    path("profile/", views.profile, name="profile"),
    path("theme/", views.set_theme, name="set_theme"),
    path("verification/", views.verification, name="verification"),
    path("private-docs/<str:token>/", views.private_document, name="private_document"),
]
