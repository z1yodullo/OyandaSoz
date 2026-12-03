def chat_unread(request):
    """Значок чата в шапке: клиенту — непрочитанные ответы, команде — диалоги с новыми сообщениями."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    from . import services
    from .models import Conversation

    if user.is_staff:
        return {"chat_unread_count": services.unread_conversations_for_team().count()}
    if not services.can_use_chat(user):
        return {}
    conversation = Conversation.objects.filter(client=user).first()
    return {"chat_unread_count": conversation.unread_for_client() if conversation else 0}
