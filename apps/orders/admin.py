"""
Рабочее место менеджера: заказы, платежи наличными, статусы, сводка.

- Цена/наценка/доставка/количество/% предоплаты редактируются, пока заказ «Новый» или «Согласован».
- Платежи добавляются строками внизу карточки; сохранённые платежи не меняются и не удаляются.
- Статус меняется кнопками над карточкой (с комментарием) — всё пишется в историю.
"""

from django import forms
from django.contrib import admin, messages
from unfold.admin import ModelAdmin, TabularInline
from django.core.exceptions import PermissionDenied
from django.forms.models import BaseInlineFormSet
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from apps.core.templatetags.ui import money

from . import services
from .forms import OrderAdminForm, PhoneOrderForm, StatusChangeForm
from .models import Order, OrderStatus, OrderStatusChange, Payment
from .reports import build_summary

PRICE_FIELDS = ("quantity", "markup_percent", "client_price", "delivery_cost", "prepayment_percent")


class PaymentInlineFormSet(BaseInlineFormSet):
    """Новые платежи проверяются сервисом (без переплаты клиента/дилеру, возврат ≤ полученного)."""

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        pending = []
        for form in self.forms:
            if form.instance.pk or not form.has_changed() or not hasattr(form, "cleaned_data"):
                continue
            kind, amount = form.cleaned_data.get("kind"), form.cleaned_data.get("amount")
            if not kind:
                continue
            try:
                services.validate_payment(self.instance, kind, amount, pending)
            except services.OrderError as exc:
                raise forms.ValidationError(str(exc)) from exc
            pending.append((kind, amount))


class PaymentInline(TabularInline):
    model = Payment
    formset = PaymentInlineFormSet
    extra = 1
    fields = ("kind", "amount", "paid_at", "note", "created_by")
    readonly_fields = ("created_by",)
    verbose_name_plural = _("Платежи наличными (сохранённые не меняются; ошибку исправляйте возвратом)")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class StatusHistoryInline(TabularInline):
    model = OrderStatusChange
    extra = 0
    fields = ("created_at", "from_status", "to_status", "changed_by", "comment")
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


def _money_display(attr, label):
    @admin.display(description=label)
    def display(self, obj):
        return money(getattr(obj, attr)) if obj and obj.pk else "—"

    return display


@admin.register(Order)
class OrderAdmin(ModelAdmin):
    form = OrderAdminForm
    change_form_template = "admin/orders/order/change_form.html"
    change_list_template = "admin/orders/order/change_list.html"
    list_display = ("number_display", "title", "supplier", "dealer", "status", "client_total_display",
                    "client_due_display", "dealer_due_display", "manager", "created_at")
    list_filter = ("status", "source", "manager", "created_at")
    search_fields = ("id", "title", "supplier__user__email", "supplier__user__phone", "supplier__company_name",
                     "dealer__company_name", "delivery_address")
    list_select_related = ("supplier__user", "dealer", "manager")
    date_hierarchy = "created_at"
    inlines = [PaymentInline, StatusHistoryInline]

    calc_fields = (
        "goods_total_display", "client_total_display", "prepayment_amount_display", "client_paid_display",
        "client_due_display", "dealer_total_display", "dealer_paid_display", "dealer_due_display",
        "margin_display", "refund_due_display",
    )
    base_readonly = (
        "number_display", "status", "source", "created_at", "updated_at", "supplier_contact", "dealer_contact",
        "listing", "demand", "title", "unit_name", "dealer_price", "client_comment",
    ) + calc_fields

    fieldsets = (
        (None, {"fields": ("number_display", "status", "source", "manager", "created_at", "updated_at")}),
        (_("Клиент (снабженец)"), {"fields": ("supplier_contact", "delivery_address", "desired_date", "client_comment")}),
        (_("Товар и дилер"), {"fields": ("title", "unit_name", "quantity", "dealer_contact", "listing", "demand")}),
        (
            _("Цены"),
            {
                "fields": ("dealer_price", "markup_percent", "client_price", "delivery_cost", "prepayment_percent"),
                "description": _(
                    "Измените наценку — наша цена пересчитается, и наоборот. "
                    "Редактируется, пока заказ «Новый» или «Согласован»."
                ),
            },
        ),
        (_("Расчёт"), {"fields": calc_fields}),
        (_("Для команды"), {"fields": ("manager_note",)}),
    )

    number_display = admin.display(description=_("номер"), ordering="id")(lambda self, obj: obj.number)
    goods_total_display = _money_display("goods_total", _("товар (наша цена × кол-во)"))
    client_total_display = _money_display("client_total", _("сумма клиента"))
    prepayment_amount_display = _money_display("prepayment_amount", _("предоплата"))
    client_paid_display = _money_display("client_paid", _("оплачено клиентом"))
    client_due_display = _money_display("client_due", _("долг клиента"))
    dealer_total_display = _money_display("dealer_total", _("сумма дилеру"))
    dealer_paid_display = _money_display("dealer_paid", _("выплачено дилеру"))
    dealer_due_display = _money_display("dealer_due", _("долг дилеру"))
    margin_display = _money_display("margin", _("наша наценка"))
    refund_due_display = _money_display("refund_due", _("вернуть клиенту"))

    def get_queryset(self, request):
        return super().get_queryset(request).with_payments()

    def has_delete_permission(self, request, obj=None):
        return False  # заказы не удаляем — отменяем

    def add_view(self, request, form_url="", extra_context=None):
        """«Добавить заказ» — заказ по телефону: своя короткая форма, расчёт — тем же сервисом."""
        if not self.has_add_permission(request):
            raise PermissionDenied
        form = PhoneOrderForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            try:
                order = services.create_phone_order(
                    request.user, data["supplier"], data["listing"], quantity=data["quantity"],
                    delivery_address=data["delivery_address"], desired_date=data.get("desired_date"),
                    comment=data.get("comment", ""),
                )
            except services.OrderError as exc:
                form.add_error(None, str(exc))
            else:
                self.message_user(request, _("Заказ %(n)s оформлен по телефону.") % {"n": order.number}, messages.SUCCESS)
                return redirect("admin:orders_order_change", order.pk)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "form": form,
            "title": _("Заказ по телефону"),
        }
        return render(request, "admin/orders/order/phone_order.html", context)

    def get_readonly_fields(self, request, obj=None):
        fields = self.base_readonly
        if obj is not None and not obj.prices_editable:
            fields += PRICE_FIELDS
        return fields

    @admin.display(description=_("снабженец"))
    def supplier_contact(self, obj):
        user = obj.supplier.user
        company = f" · {obj.supplier.company_name}" if obj.supplier.company_name else ""
        return format_html("{} — {} {}{}", user.get_full_name() or "—", user.phone or "", user.email, company)

    @admin.display(description=_("дилер"))
    def dealer_contact(self, obj):
        user = obj.dealer.user
        trusted = " ✅" if obj.dealer.is_trusted else ""
        return format_html("{}{} — {} {}", obj.dealer, trusted, user.phone or "", user.email)

    def save_formset(self, request, form, formset, change):
        if formset.model is not Payment:
            return super().save_formset(request, form, formset, change)
        # новые платежи — через сервис (уведомления, авто-статус «Предоплата получена»)
        for payment in formset.save(commit=False):
            if payment.pk:
                continue
            try:
                services.add_payment(
                    form.instance, payment.kind, payment.amount, request.user, payment.paid_at, payment.note
                )
            except services.OrderError as exc:
                self.message_user(request, str(exc), messages.ERROR)

    # --- Кнопки статусов и сводка ---

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        return [
            path("summary/", self.admin_site.admin_view(self.summary_view), name="%s_%s_summary" % info),
            path(
                "<path:object_id>/status/<str:status>/",
                self.admin_site.admin_view(self.status_view),
                name="%s_%s_status" % info,
            ),
        ] + super().get_urls()

    def status_view(self, request, object_id, status):
        order = get_object_or_404(Order, pk=object_id)
        if not self.has_change_permission(request, order):
            raise PermissionDenied
        if status not in OrderStatus.values:
            raise PermissionDenied
        change_url = reverse("admin:orders_order_change", args=[order.pk])
        form = StatusChangeForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                services.change_status(order, status, request.user, form.cleaned_data["comment"])
            except services.OrderError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.message_user(request, _("Статус изменён: %(s)s") % {"s": OrderStatus(status).label}, messages.SUCCESS)
            return redirect(change_url)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": order,
            "form": form,
            "new_status": OrderStatus(status).label,
            "needs_comment": status == OrderStatus.CANCELLED,
            "title": _("Сменить статус заказа %(n)s") % {"n": order.number},
        }
        return render(request, "admin/orders/order/status.html", context)

    def summary_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        today = timezone.localdate()
        date_from = parse_date(request.GET.get("from", "") or "") or today.replace(day=1)
        date_to = parse_date(request.GET.get("to", "") or "") or today
        if date_from > date_to:
            date_from, date_to = date_to, date_from
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": _("Сводка по заказам"),
            "s": build_summary(date_from, date_to),
        }
        return render(request, "admin/orders/summary.html", context)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        extra_context = extra_context or {}
        if obj is not None:
            extra_context["transitions"] = [
                (code, OrderStatus(code).label) for code in obj.allowed_transitions()
            ] if self.has_change_permission(request, obj) else []
        return super().change_view(request, object_id, form_url, extra_context)


@admin.register(Payment)
class PaymentAdmin(ModelAdmin):
    """Журнал наличных (только просмотр; платежи добавляются в карточке заказа)."""

    list_display = ("paid_at", "order", "kind", "amount_display", "note", "created_by")
    list_filter = ("kind", "paid_at")
    search_fields = ("order__id", "note")
    date_hierarchy = "paid_at"
    list_select_related = ("order", "created_by")

    amount_display = admin.display(description=_("сумма"), ordering="amount")(lambda self, obj: money(obj.amount))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

