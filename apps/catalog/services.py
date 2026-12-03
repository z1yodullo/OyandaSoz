from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

from .models import CatalogSuggestion


def submit_suggestion(suggestion: CatalogSuggestion) -> CatalogSuggestion:
    """Сохраняет предложение дилера и уведомляет тех, кто ведёт справочник."""
    from apps.accounts.permissions import team_with_perm

    suggestion.save()
    # уведомление тем, кто ведёт справочник (модератор, суперадмин), со ссылкой в панель
    for staff in team_with_perm("panel.edit_catalog"):
        notify(
            staff,
            NotificationKind.SYSTEM,
            _("Предложение в справочник: %(s)s") % {"s": suggestion},
            url=reverse("panel:catalog_suggestions"),
        )
    return suggestion


def review_suggestion(suggestion: CatalogSuggestion, status: str, admin_comment: str = ""):
    """Админ отмечает предложение принятым или отклонённым; дилер получает уведомление."""
    suggestion.status = status
    suggestion.admin_comment = admin_comment or suggestion.admin_comment
    suggestion.reviewed_at = timezone.now()
    suggestion.save(update_fields=["status", "admin_comment", "reviewed_at"])
    title = (
        _("Позиция добавлена в справочник: %(s)s")
        if status == CatalogSuggestion.Status.ACCEPTED
        else _("Предложение в справочник отклонено: %(s)s")
    ) % {"s": suggestion}
    notify(
        suggestion.author,
        NotificationKind.SYSTEM,
        title,
        suggestion.admin_comment,
        url=reverse("catalog:suggestions"),
    )
    return suggestion
