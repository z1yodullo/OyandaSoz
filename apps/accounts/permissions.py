"""
Проверки прав доступа. Вся логика «кто что может» — здесь, а не во вьюхах и шаблонах.

Декораторы на основе этих функций используются во вьюхах всех приложений.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.translation import gettext as _


def _authenticated(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active)


def is_team_member(user) -> bool:
    """Наша команда: админы и менеджеры (is_staff)."""
    return _authenticated(user) and user.is_staff


def team_members():
    return get_user_model().objects.filter(is_staff=True, is_active=True)


def team_with_perm(perm: str):
    """Активные сотрудники с правом `perm` (через группы или суперадмин) — кому слать уведомление."""
    return [u for u in team_members() if u.has_perm(perm)]


def can_block_users(user) -> bool:
    """Блокируют суперадмин и модератор (право panel.block_users). Менеджер — только предлагает."""
    return is_team_member(user) and user.has_perm("panel.block_users")


def is_supplier(user) -> bool:
    return _authenticated(user) and user.is_supplier


def is_dealer(user) -> bool:
    return _authenticated(user) and user.is_dealer


def is_verified_supplier(user) -> bool:
    if not is_supplier(user):
        return False
    profile = getattr(user, "supplier_profile", None)
    return bool(profile and profile.is_verified)


def is_verified_dealer(user) -> bool:
    if not is_dealer(user):
        return False
    profile = getattr(user, "dealer_profile", None)
    return bool(profile and profile.is_verified)


def can_create_demand(user) -> bool:
    """Разместить заявку может только верифицированный снабженец."""
    return is_verified_supplier(user)


def can_place_order(user) -> bool:
    """Оформить «Заказать через нас» может только верифицированный снабженец."""
    return is_verified_supplier(user)


def can_handle_chats(user) -> bool:
    """Чаты с клиентами ведут сотрудники с разделом «Чаты» (менеджер, суперадмин)."""
    return is_team_member(user) and user.has_perm("panel.section_chats")


def can_browse_catalog(user) -> bool:
    """
    Каталог и карточки товаров (НАШИ цены с наценкой, товары и цены других дилеров) — всем, кроме дилеров.
    Дилер видит только свои товары и свою цену («Мои товары»).
    """
    return not is_dealer(user)


def can_manage_listings(user) -> bool:
    """Заводить товары может любой дилер; в каталоге они появятся после верификации."""
    return is_dealer(user)


def can_view_dealer_price(user, listing=None) -> bool:
    """
    Цену дилера видят только сам дилер-владелец и сотрудники с правом panel.view_dealer_price
    (суперадмин, менеджер). Модератор и снабженец — никогда.
    """
    if is_team_member(user):
        return user.has_perm("panel.view_dealer_price")
    if listing is None:
        return False
    return is_dealer(user) and listing.dealer.user_id == user.pk


def can_view_private_documents(user) -> bool:
    """Документы верификации видят только сотрудники с явным правом (не менеджеры)."""
    return is_team_member(user) and user.has_perm("accounts.view_verificationdocument")


# --- Декораторы -------------------------------------------------------------------


def role_required(check, message=None):
    """
    Пускает во вьюху, только если `check(user)` истинно.
    Иначе — 403 (неподходящая роль).
    """

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if not check(request.user):
                raise PermissionDenied(message or _("Нет доступа."))
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


supplier_required = role_required(is_supplier, "Раздел доступен только снабженцам.")
dealer_required = role_required(is_dealer, "Раздел доступен только дилерам.")
team_required = role_required(is_team_member, "Раздел доступен только нашей команде.")


def catalog_access_required(view):
    """Каталог и главная: дилера отправляем в «Мои товары» (проверка на сервере, не только скрытая ссылка)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not can_browse_catalog(request.user):
            if not getattr(request, "htmx", False):
                messages.info(request, _("Каталог с ценами платформы доступен покупателям. Ваши товары — здесь."))
            return redirect("listings:dealer_list")
        return view(request, *args, **kwargs)

    return wrapper


def verified_supplier_required(view):
    """Снабженец без верификации отправляется на страницу верификации с подсказкой."""

    @wraps(view)
    @supplier_required
    def wrapper(request, *args, **kwargs):
        if not is_verified_supplier(request.user):
            messages.warning(
                request,
                _("Чтобы размещать заявки и оформлять заказы, пройдите верификацию."),
            )
            return redirect("accounts:verification")
        return view(request, *args, **kwargs)

    return wrapper
