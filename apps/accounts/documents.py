"""
Временные ссылки на документы верификации.

Прямых ссылок на файлы нет: ссылка содержит подписанный токен (id документа + id сотрудника),
живёт PRIVATE_DOC_LINK_TTL секунд и работает только у того, кому выдана. При открытии права
проверяются заново, а просмотр пишется в журнал действий.
"""

from django.conf import settings
from django.core import signing
from django.urls import reverse

SALT = "accounts.private-document"


def document_url(doc, user) -> str:
    token = signing.dumps({"d": doc.pk, "u": user.pk}, salt=SALT)
    return reverse("accounts:private_document", args=[token])


def resolve_token(token: str, user) -> int | None:
    """id документа из токена, если токен подлинный, не просрочен и выдан этому пользователю."""
    try:
        data = signing.loads(token, salt=SALT, max_age=settings.PRIVATE_DOC_LINK_TTL)
    except signing.BadSignature:  # в т.ч. SignatureExpired
        return None
    if not isinstance(data, dict) or data.get("u") != user.pk:
        return None
    return data.get("d")
