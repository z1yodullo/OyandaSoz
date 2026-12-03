from .sections import menu_for


def panel(request):
    """Меню и счётчики — только на страницах панели (остальной сайт не платит лишними запросами)."""
    if not request.path.startswith("/panel/"):
        return {}
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.is_staff:
        return {}
    from .services import counters

    return {
        "panel_menu": menu_for(user),
        "panel_counters": counters(user),
        "panel_section": getattr(request, "panel_section", ""),
    }
