"""
Раздел «Настройки» (право `panel.section_settings` — только суперадмин):
- наценка по умолчанию и % предоплаты (`PlatformSettings`), наценки категорий;
- сотрудники: список, добавить, роль (Менеджер / Модератор / Суперадмин), сброс 2FA, блокировка.
Все изменения пишутся в журнал (сигналы apps.audit и сервисы).
"""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts import services as account_services
from apps.accounts import staff as staff_services
from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.catalog.models import Category
from apps.core.models import PlatformSettings

from .forms import PlatformSettingsForm, StaffCreateForm, StaffRoleForm
from .sections import panel_view

MAX_MARKUP = Decimal("500")


@panel_view("settings")
def settings_index(request):
    platform = PlatformSettings.load()
    form = PlatformSettingsForm(instance=platform)
    categories = Category.objects.order_by("order", "name")
    return render(
        request,
        "panel/settings/index.html",
        {"form": form, "categories": categories, "platform": platform, "settings_tab": "prices"},
    )


@require_POST
@panel_view("settings")
def settings_platform(request):
    form = PlatformSettingsForm(request.POST, instance=PlatformSettings.load())
    if form.is_valid():
        form.save()  # журнал — сигнал apps.audit (SETTINGS_CHANGED)
        messages.success(request, _("Настройки сохранены. Новые заказы получат эти значения."))
        return redirect("panel:settings")
    categories = Category.objects.order_by("order", "name")
    return render(request, "panel/settings/index.html",
                  {"form": form, "categories": categories, "settings_tab": "prices"}, status=400)


@require_POST
@panel_view("settings")
def settings_markups(request):
    """Наценки категорий одной формой: поле markup_<id>; пусто — общая наценка по умолчанию."""
    errors, changed = [], 0
    for category in Category.objects.all():
        key = f"markup_{category.pk}"
        if key not in request.POST:
            continue
        raw = request.POST[key].strip().replace(",", ".")
        value = None
        if raw:
            try:
                value = Decimal(raw).quantize(Decimal("0.01"))
            except InvalidOperation:
                errors.append(category.name)
                continue
            if value < 0 or value > MAX_MARKUP:
                errors.append(category.name)
                continue
        if category.markup_percent != value:
            category.markup_percent = value
            category.save(update_fields=["markup_percent"])  # журнал — сигнал apps.audit
            changed += 1
    if errors:
        messages.error(request, _("Наценка должна быть числом от 0 до 500: %(names)s.") % {"names": ", ".join(errors)})
    if changed:
        messages.success(request, _("Наценки обновлены: %(n)s. Цены в каталоге пересчитаются сразу.") % {"n": changed})
    elif not errors:
        messages.info(request, _("Изменений нет."))
    return redirect("panel:settings")


# --- Сотрудники ----------------------------------------------------------------------------------


@panel_view("settings")
def staff_list(request):
    rows = [
        {"user": u, "role": staff_services.role_label(u), "mfa": staff_services.has_mfa(u)}
        for u in staff_services.staff_queryset()
    ]
    return render(request, "panel/settings/staff.html", {"rows": rows, "settings_tab": "staff"})


@panel_view("settings")
def staff_create(request):
    form = StaffCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user = staff_services.create_staff(
                request.user, email=data["email"], first_name=data["first_name"], last_name=data["last_name"],
                phone=data["phone"], role=data["role"], password=data["password1"],
            )
        except staff_services.StaffError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, _("Сотрудник %(email)s добавлен. При первом входе он подключит 2FA.") % {"email": user.email})
            return redirect("panel:staff_detail", pk=user.pk)
    return render(request, "panel/settings/staff_form.html", {"form": form, "settings_tab": "staff"})


def _get_staff(pk):
    user = get_object_or_404(User.objects.prefetch_related("groups"), pk=pk)
    if not user.is_staff:
        raise Http404
    return user


@panel_view("settings")
def staff_detail(request, pk):
    member = _get_staff(pk)
    return render(
        request,
        "panel/settings/staff_detail.html",
        {
            "member": member,
            "role": staff_services.role_of(member),
            "role_label": staff_services.role_label(member),
            "mfa": staff_services.has_mfa(member),
            "role_form": StaffRoleForm(initial={"role": staff_services.role_of(member)}),
            "is_self": member.pk == request.user.pk,
            "history": AuditLog.objects.filter(actor=member).order_by("-created_at")[:15],
            "service_rating": _service_rating(member),
            "settings_tab": "staff",
        },
    )


@require_POST
@panel_view("settings")
def staff_role(request, pk):
    member = _get_staff(pk)
    form = StaffRoleForm(request.POST)
    if form.is_valid():
        try:
            staff_services.set_role(request.user, member, form.cleaned_data["role"])
            messages.success(request, _("Роль изменена."))
        except staff_services.StaffError as exc:
            messages.error(request, str(exc))
    return redirect("panel:staff_detail", pk=member.pk)


@require_POST
@panel_view("settings")
def staff_reset_mfa(request, pk):
    member = _get_staff(pk)
    try:
        staff_services.reset_mfa(request.user, member)
        messages.success(request, _("2FA сброшена. При следующем входе сотрудник подключит приложение заново."))
    except staff_services.StaffError as exc:
        messages.error(request, str(exc))
    return redirect("panel:staff_detail", pk=member.pk)


@require_POST
@panel_view("settings")
def staff_block(request, pk):
    member = _get_staff(pk)
    try:
        if member.is_active:
            account_services.block_user(member, request.user, request.POST.get("reason", ""))
            messages.warning(request, _("Сотрудник заблокирован."))
        else:
            account_services.unblock_user(member, request.user)
            messages.success(request, _("Сотрудник разблокирован."))
    except account_services.VerificationError as exc:
        messages.error(request, str(exc))
    return redirect("panel:staff_detail", pk=member.pk)



# --- Рейтинги и уровни -----------------------------------------------------------------------------


@panel_view("settings")
def settings_ratings(request):
    """Веса формулы trust score, параметры байесовского рейтинга и пороги уровней."""
    from apps.audit.models import AuditAction
    from apps.audit.services import log_action
    from apps.ratings.models import RatingSettings
    from apps.ratings.tasks import recalc_all_dealers

    from .forms import RatingSettingsForm

    instance = RatingSettings.load()
    form = RatingSettingsForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        changed = {name: str(form.cleaned_data[name]) for name in form.changed_data}
        form.save()
        if changed:
            log_action(AuditAction.SETTINGS_CHANGED, obj=instance, **changed)
            try:
                recalc_all_dealers.delay()  # новые веса/пороги — сразу для всех дилеров
            except Exception:  # noqa: BLE001 — очередь недоступна: считаем сразу
                recalc_all_dealers()
        messages.success(request, _("Настройки рейтингов сохранены. Показатели дилеров пересчитываются."))
        return redirect("panel:settings_ratings")
    groups = [
        (_("Рейтинг качества (байесовский)"), ["prior_rating", "prior_weight"]),
        (_("Оценки менеджеров"), ["prior_manager_share", "prior_manager_weight"]),
        (_("Веса trust score (баллы из 100)"), ["weight_quality", "weight_manager", "weight_volume",
                                                "weight_discipline", "bonus_verified", "bonus_trusted",
                                                "volume_full_at", "discipline_full_penalty_at"]),
        (_("Штрафы за 180 дней"), ["penalty_dealer_cancel", "penalty_problem", "penalty_complaint", "penalty_claim", "penalty_cap"]),
        (_("Уровень «Опытный»"), ["mid_orders", "mid_rating", "mid_trust"]),
        (_("Уровень «Эксперт»"), ["expert_orders", "expert_rating", "expert_trust", "expert_no_problems_days"]),
        (_("Запас при понижении уровня"), ["down_margin_trust", "down_margin_rating"]),
    ]
    return render(request, "panel/settings/ratings.html", {
        "form": form, "settings_tab": "ratings",
        "groups": [(title, [form[name] for name in names]) for title, names in groups],
    })


def _service_rating(member):
    """Средняя оценка «Доставка и обслуживание» по заказам, где сотрудник был менеджером."""
    from django.db.models import Avg, Count

    from apps.ratings.models import OrderReview

    agg = OrderReview.objects.filter(manager=member, excluded=False).aggregate(avg=Avg("service"), n=Count("pk"))
    return agg if agg["n"] else None


# --- Синглтоны-настройки: подбор дилеров, напоминания ---------------------------------------------


def _singleton_page(request, model, *, tab, title, intro, groups, url_name):
    """Одна форма на модель-синглтон (`load()`), изменения — в журнал."""
    from django import forms as dj_forms

    from apps.audit.models import AuditAction
    from apps.audit.services import log_action

    form_class = dj_forms.modelform_factory(model, exclude=("updated_at",))
    instance = model.load()
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        changed = {name: str(form.cleaned_data[name]) for name in form.changed_data}
        form.save()
        if changed:
            log_action(AuditAction.SETTINGS_CHANGED, obj=instance, **changed)
        messages.success(request, _("Настройки сохранены."))
        return redirect(url_name)
    return render(request, "panel/settings/generic.html", {
        "form": form, "settings_tab": tab, "title": title, "intro": intro,
        "groups": [(t, [form[n] for n in names]) for t, names in groups],
    })


@panel_view("settings")
def settings_ranking(request):
    from apps.listings.models import RankingSettings

    return _singleton_page(
        request, RankingSettings, tab="ranking", title=_("Подбор дилеров"), url_name="panel:settings_ranking",
        intro=_("Оценка товара = Σ вес × показатель (0–1) / сумма весов, итог 0–100. Используется в автоподборе по "
                "заявкам, в сортировке каталога «Рекомендуем» и в карточке заявки в панели (разбивка «почему выше»)."),
        groups=[(_("Веса"), ["weight_price", "weight_trust", "weight_rating", "weight_level", "weight_volume",
                             "weight_freshness", "weight_cancels"])],
    )
