from django import template
from django.utils.html import format_html

from apps.accounts.models import VerificationStatus

register = template.Library()

_BADGE_CLASSES = {
    VerificationStatus.NOT_SUBMITTED: "bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-300",
    VerificationStatus.PENDING: "bg-amber-100 text-amber-900 dark:bg-amber-500/15 dark:text-amber-300",
    VerificationStatus.APPROVED: "bg-brand-green-100 text-brand-green-800 dark:bg-brand-green-400/15 dark:text-brand-green-300",
    VerificationStatus.REJECTED: "bg-red-100 text-red-800 dark:bg-red-500/15 dark:text-red-300",
}


@register.simple_tag
def verification_badge(profile):
    """Цветной значок статуса верификации."""
    status = profile.verification_status
    return format_html(
        '<span class="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium {}">{}</span>',
        _BADGE_CLASSES.get(status, ""),
        profile.get_verification_status_display(),
    )


@register.simple_tag(takes_context=True)
def private_doc_url(context, doc):
    """Временная ссылка на документ верификации для текущего сотрудника."""
    from apps.accounts.documents import document_url

    return document_url(doc, context["request"].user)
