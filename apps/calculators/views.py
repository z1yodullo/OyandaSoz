"""
Страницы калькуляторов: /calculators/ (для всех), расчёт через GET (HTMX обновляет только результат,
без JS — обычная отправка формы), «Добавить в заявку» — POST, количество пересчитывается на сервере
(клиентским числам не доверяем).
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.permissions import is_supplier, supplier_required
from apps.core.security import rate_limit
from apps.procurement import services as procurement

from . import services
from .formulas import CalcError
from .registry import BY_SLUG


def _form_values(data):
    """Поля расчёта без служебных (csrf, выбранные строки) — чтобы вернуться к тому же расчёту."""
    return [(k, v) for k, v in data.items() if k not in ("csrfmiddlewaretoken", "line")]


def calculator_list(request):
    calculators = list(services.active_calculators())
    for calc in calculators:
        calc.icon = BY_SLUG[calc.slug].icon
    return render(request, "calculators/list.html", {"calculators": calculators})


def _run(calculator, data, user):
    """(form, outcome|None). Ошибка формулы — ошибка формы."""
    form = services.form_for(calculator, data)
    outcome = None
    if data is not None and form.is_valid():
        try:
            outcome = services.calculate(calculator, form.cleaned_data, user)
        except CalcError as exc:
            form.add_error(None, str(exc))
    return form, outcome


def calculator_detail(request, slug):
    calculator = get_object_or_404(services.active_calculators(), slug=slug)
    data = request.GET if request.GET else None
    form, outcome = _run(calculator, data, request.user)
    context = {
        "calculator": calculator,
        "form": form,
        "outcome": outcome,
        "disclaimer": services.DISCLAIMER,
        "can_draft": is_supplier(request.user),
        "values": _form_values(request.GET),
    }
    if getattr(request, "htmx", False):
        return render(request, "calculators/_result.html", context)
    return render(request, "calculators/detail.html", context)


@require_POST
@supplier_required
@rate_limit("form")
def calculator_to_draft(request, slug):
    calculator = get_object_or_404(services.active_calculators(), slug=slug)
    form, outcome = _run(calculator, request.POST, request.user)
    back = f"{reverse('calculators:detail', args=[slug])}?{urlencode(_form_values(request.POST))}"
    if outcome is None:
        messages.error(request, _("Проверьте данные расчёта."))
        return redirect(back)
    chosen = set(request.POST.getlist("line"))
    items = [
        (row.product, row.grade, row.quantity, calculator.name)
        for row in outcome.rows
        if row.linked and row.code in chosen
    ]
    if not items:
        messages.error(request, _("Отметьте хотя бы один материал из справочника."))
        return redirect(back)
    try:
        procurement.add_to_draft(request.user.supplier_profile, items)
    except procurement.DemandError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    messages.success(request, _("Добавлено в черновик заявки: %(n)s поз.") % {"n": len(items)})
    return redirect("procurement:draft")
