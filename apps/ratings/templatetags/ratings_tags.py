"""Уровень дилера и звёзды рейтинга для шаблонов."""

from decimal import ROUND_HALF_UP, Decimal

from django import template
from django.utils.html import format_html

from apps.ratings.models import LEVEL_ICONS, DealerLevel

register = template.Library()


@register.filter
def level_label(level):
    try:
        return DealerLevel(level).label
    except ValueError:
        return ""


@register.filter
def level_icon(level):
    return LEVEL_ICONS.get(level, "")


@register.simple_tag
def stars(value, size="text-base"):
    """★★★★☆ по значению 0–5 (округление до целого) + текст для скринридера."""
    if value is None:
        return ""
    full = int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return format_html(
        '<span class="{} text-amber-500 dark:text-amber-400" aria-hidden="true">{}</span>'
        '<span class="sr-only">{} из 5</span>',
        size, "★" * full + "☆" * (5 - full), value,
    )
