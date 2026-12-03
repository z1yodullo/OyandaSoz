def unread_notifications(request):
    """Число непрочитанных уведомлений для значка в шапке."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    return {"unread_notifications_count": user.notifications.filter(is_read=False).count()}
