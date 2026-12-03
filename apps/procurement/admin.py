"""Админка заявок: менеджер видит заявку, подбор и все предложения дилеров с ценой дилера и нашей."""

from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline
from django.utils.translation import gettext_lazy as _

from apps.core.templatetags.ui import money

from .models import Demand, DemandOffer


class DemandOfferInline(TabularInline):
    model = DemandOffer
    extra = 0
    can_delete = False
    fields = ("listing", "dealer", "dealer_price", "our_price", "status", "created_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description=_("цена дилера"))
    def dealer_price(self, obj):
        return money(obj.listing.price)

    @admin.display(description=_("наша цена"))
    def our_price(self, obj):
        return money(obj.listing.client_price)


@admin.register(Demand)
class DemandAdmin(ModelAdmin):
    list_display = ("id", "title", "quantity", "supplier", "budget_display", "district", "status", "offers_count", "created_at")
    list_filter = ("status", "product__category", "district")
    search_fields = ("id", "product__name", "grade__name", "supplier__user__email", "supplier__company_name")
    list_select_related = ("product", "grade", "supplier__user", "district")
    date_hierarchy = "created_at"
    readonly_fields = ("supplier", "created_at", "updated_at", "closed_at")
    raw_id_fields = ("product", "grade")
    inlines = [DemandOfferInline]
    fieldsets = (
        (None, {"fields": ("supplier", "product", "grade", "quantity", "budget_type", "budget", "district", "needed_by", "comment")}),
        (_("Статус"), {"fields": ("status", "closed_at", "created_at", "updated_at")}),
    )

    def has_add_permission(self, request):
        return False  # заявки размещают снабженцы на сайте

    @admin.display(description=_("бюджет"))
    def budget_display(self, obj):
        if obj.budget is None:
            return "—"
        return f"{money(obj.budget)} ({obj.get_budget_type_display().lower()})"

    @admin.display(description=_("предложений"))
    def offers_count(self, obj):
        return obj.offers.count()
