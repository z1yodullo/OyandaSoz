from django import template

register = template.Library()


@register.filter
def sent_by(message, user) -> bool:
    """Сообщение отправил этот пользователь (своё — справа)."""
    return bool(user and message.sender_id == user.pk)
