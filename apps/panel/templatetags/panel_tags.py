"""
Компоненты панели: цветные бейджи статусов (одинаковые во всех разделах), иконки, счётчики.

Цвета бейджей — пары светлая/тёмная тема из CLAUDE.md («Тема и бренд»), контраст ≥ 4.5:1.
Статус всегда подписан словом — цвет никогда не единственный носитель смысла.
"""

from django import template
from django.utils.html import format_html

from apps.accounts.models import VerificationStatus
from apps.orders.models import OrderStatus

register = template.Library()

TONES = {
    "slate": "bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-300",
    "sky": "bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-300",
    "brand": "bg-brand-100 text-brand-800 dark:bg-brand-400/15 dark:text-brand-300",
    "amber": "bg-amber-100 text-amber-900 dark:bg-amber-500/15 dark:text-amber-300",
    "green": "bg-brand-green-100 text-brand-green-800 dark:bg-brand-green-400/15 dark:text-brand-green-300",
    "red": "bg-red-100 text-red-800 dark:bg-red-500/15 dark:text-red-300",
}

ORDER_TONES = {
    OrderStatus.NEW: "sky",
    OrderStatus.CONFIRMED: "amber",
    OrderStatus.PREPAID: "amber",
    OrderStatus.DELIVERING: "amber",
    OrderStatus.DELIVERED: "amber",
    OrderStatus.COMPLETED: "green",
    OrderStatus.CANCELLED: "slate",
}

VERIFICATION_TONES = {
    VerificationStatus.NOT_SUBMITTED: "slate",
    VerificationStatus.PENDING: "amber",
    VerificationStatus.APPROVED: "green",
    VerificationStatus.REJECTED: "red",
}

BADGE_HTML = '<span class="inline-flex items-center whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium {}">{}</span>'


@register.simple_tag
def badge(text, tone="slate"):
    return format_html(BADGE_HTML, TONES.get(tone, TONES["slate"]), text)


@register.simple_tag
def order_status_badge(status):
    """Бейдж статуса заказа: {% order_status_badge order.status %}."""
    try:
        status = OrderStatus(status)
    except ValueError:
        return badge(status)
    return badge(status.label, ORDER_TONES.get(status, "slate"))


@register.simple_tag
def verification_status_badge(status):
    try:
        status = VerificationStatus(status)
    except ValueError:
        return badge(status)
    return badge(status.label, VERIFICATION_TONES.get(status, "slate"))


@register.filter
def get_item(mapping, key):
    """{{ panel_counters|get_item:section.counter }}"""
    if not mapping or not key:
        return None
    return mapping.get(key)


@register.simple_tag
def icon(path, cls="size-5"):
    """Иконка heroicons (outline) по пути SVG."""
    return format_html(
        '<svg class="{}" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" aria-hidden="true">'
        '<path stroke-linecap="round" stroke-linejoin="round" d="{}"/></svg>',
        cls,
        path,
    )


@register.simple_tag
def sort_url(state, key):
    """{% sort_url state "date" %} — ссылка заголовка колонки (ListState)."""
    return state.sort_link(key)


@register.simple_tag
def page_url(state, number):
    return state.query_for_page(number)
