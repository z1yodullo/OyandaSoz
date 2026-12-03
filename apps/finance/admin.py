"""Django admin (только суперадмин): категории расходов и настройки сроков. Записи кассы — только просмотр."""

from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import CashEntry, ExpenseCategory, FinanceSettings


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(ModelAdmin):
    list_display = ("name", "is_active", "order")
    list_editable = ("is_active", "order")


@admin.register(FinanceSettings)
class FinanceSettingsAdmin(ModelAdmin):
    list_display = ("__str__", "prepayment_days", "balance_days")

    def has_add_permission(self, request):
        return not FinanceSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CashEntry)
class CashEntryAdmin(ModelAdmin):
    list_display = ("entry_date", "holder", "kind", "amount", "order", "receipt_no", "reverses")
    list_filter = ("kind", "entry_date")
    list_select_related = ("holder", "order")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
