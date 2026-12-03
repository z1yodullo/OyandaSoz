"""Шаблонные фильтры для интерфейса."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template
from django.utils.translation import gettext as _

from apps.core.masking import mask_contacts as _mask_contacts

register = template.Library()


@register.filter
def mask_contacts(value):
    """Телефоны, email и мессенджеры в тексте → «***» (текст снабженца для дилера и т.п.)."""
    return _mask_contacts(value or "")


@register.filter
def money(value):
    """1234567.5 → «1 234 567,50 сом.»; целые суммы без копеек: «1 200 сом.»."""
    if value in (None, ""):
        return ""
    try:
        amount = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return value
    whole, frac = f"{amount:,.2f}".split(".")
    whole = whole.replace(",", " ")
    text = whole if frac == "00" else f"{whole},{frac}"
    return f"{text} {_('сом.')}"


@register.filter
def qty(value):
    """Количество без лишних нулей: 10.00 → 10, 2.50 → 2,5."""
    if value in (None, ""):
        return ""
    try:
        d = Decimal(value).normalize()
    except (InvalidOperation, TypeError, ValueError):
        return value
    text = f"{d:f}"
    return text.replace(".", ",")


@register.filter
def multiply(value, arg):
    """Произведение двух чисел Decimal (цена × количество) с округлением до копеек."""
    try:
        return (Decimal(value) * Decimal(arg)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return ""


@register.simple_tag(takes_context=True)
def query_replace(context, **kwargs):
    """Текущие GET-параметры с заменой части значений (для ссылок пагинации)."""
    params = context["request"].GET.copy()
    for key, value in kwargs.items():
        params[key] = value
    return params.urlencode()
