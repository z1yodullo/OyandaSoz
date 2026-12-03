from urllib.parse import urlencode

from django.shortcuts import redirect
from django.urls import reverse

from apps.core.security import admin_prefix

# Пути, доступные пользователю без роли (вход/выход, сама страница выбора роли, служебное)
EXEMPT_PREFIXES = ("/accounts/", "/onboarding/", "/static/", "/media/", "/healthz/", "/i18n/")


class RoleRequiredMiddleware:
    """
    После входа через Google у пользователя ещё нет роли.
    Пока он её не выберет — отправляем на страницу выбора роли.
    Сотрудников (is_staff) не трогаем: им роль не нужна.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None
            and user.is_authenticated
            and not user.is_staff
            and not user.role
            and not request.path.startswith(EXEMPT_PREFIXES + (admin_prefix(),))
        ):
            query = urlencode({"next": request.get_full_path()})
            return redirect(f"{reverse('accounts:onboarding_role')}?{query}")
        return self.get_response(request)
