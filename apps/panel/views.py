"""
Панель управления команды (/panel/). Каждая вьюха — под `panel_view("<раздел>")`:
права проверяются на сервере, а не только скрытием пунктов меню.
"""

from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET

from apps.core.alerts import celery_problem

from . import charts, services
from .sections import can_use_panel, panel_view

PERIOD_SESSION_KEY = "panel_dashboard_period"


@panel_view("dashboard")
def dashboard(request):
    period = request.GET.get("period") or request.session.get(PERIOD_SESSION_KEY, "today")
    if period not in services.PERIODS:
        period = "today"
    request.session[PERIOD_SESSION_KEY] = period  # фильтр запоминается

    data = services.counters(request.user)
    series = services.daily_series(request.user)
    chart_orders = charts.bar_chart(_("Заказы по дням"), series, lambda p: p.orders, charts.fmt_int) if series else None
    chart_revenue = None
    if series and request.user.has_perm("panel.view_revenue"):
        chart_revenue = charts.bar_chart(_("Наш доход по дням"), series, lambda p: p.revenue, charts.fmt_money)
    return render(
        request,
        "panel/dashboard.html",
        {
            "cards": services.todo_cards(request.user, data),
            "period": period,
            "periods": services.PERIODS,
            "stats": services.period_stats(request.user, period),
            "series": series,
            "chart_orders": chart_orders,
            "chart_revenue": chart_revenue,
            # суперадмину — красная плашка, если фоновые задачи (Celery) молчат
            "ops_problem": celery_problem() if request.user.is_superuser else "",
        },
    )


def _panel_user_required(request):
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff and can_use_panel(user)):
        raise Http404


@require_GET
def search(request):
    """Глобальный поиск: номер заказа, имя, email, телефон, ИНН — только по разделам сотрудника."""
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(request.get_full_path())
    _panel_user_required(request)
    results = services.search(request.user, request.GET.get("q", ""))
    return render(request, "panel/search.html", {"results": results})


@require_GET
def counters(request):
    """Счётчики для бейджей меню (обновляются без перезагрузки по событию WebSocket)."""
    if not request.user.is_authenticated:
        raise Http404
    _panel_user_required(request)
    return JsonResponse(services.counters(request.user))
