from django.db import connection
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, JsonResponse
from django.shortcuts import render

from apps.accounts.permissions import catalog_access_required


@catalog_access_required
def home(request):
    """Главная: поиск и категории справочника."""
    from apps.catalog.models import Category

    categories = Category.objects.filter(is_active=True)
    return render(request, "core/home.html", {"categories": categories})


def styleguide(request):
    """Образец «золотого» стиля: палитра, кнопки, поля, карточки, бейджи, таблица. Только суперадмину."""
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not request.user.is_superuser:
        raise Http404
    return render(request, "core/styleguide.html", {"themes": ["current", "dark"]})


def manifest(request):
    """PWA manifest: иконки берутся через {% static %}, поэтому это шаблон, а не статический файл."""
    return render(request, "core/manifest.webmanifest", content_type="application/manifest+json")


def healthz(request):
    """Проверка живости для docker-compose: отвечает, если доступна БД."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})
