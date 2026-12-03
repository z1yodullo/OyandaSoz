from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve

from apps.accounts.views import confirm_email_code
from apps.core.security import admin_has_permission, admin_login
from apps.core.views import healthz

# Django admin — запасной инструмент: адрес из .env (ADMIN_URL), вход — общий (пароль + 2FA + axes)
admin.site.has_permission = admin_has_permission
admin.site.login = admin_login

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    # страница ввода кода подтверждения email — наша обёртка над allauth (защита от цикла редиректов)
    path("accounts/confirm-email/", confirm_email_code, name="account_email_verification_sent"),
    path("accounts/", include("allauth.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    path("healthz/", healthz, name="healthz"),
    path("notifications/", include("apps.notifications.urls")),
    path("panel/", include("apps.panel.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.catalog.urls")),
    path("", include("apps.listings.urls")),
    path("", include("apps.procurement.urls")),
    path("", include("apps.orders.urls")),
    path("", include("apps.ratings.urls")),
    path("", include("apps.chat.urls")),
    path("", include("apps.calculators.urls")),
    path("", include("apps.claims.urls")),
    path("", include("apps.core.urls")),
]

# Публичные медиа (фото товаров). Приватные документы здесь НЕ раздаются никогда.
if settings.SERVE_MEDIA:
    urlpatterns += [
        re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
    ]
