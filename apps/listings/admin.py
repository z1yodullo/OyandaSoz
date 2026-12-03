from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from .models import Listing, ListingPhoto, hide_cutoff, stale_cutoff


class FreshnessFilter(admin.SimpleListFilter):
    title = _("актуальность цены")
    parameter_name = "freshness"

    def lookups(self, request, model_admin):
        return [
            ("fresh", _("Свежие (< 5 дней)")),
            ("stale", _("Цена может быть неактуальной (5–7 дней)")),
            ("expired", _("Скрыты (7+ дней)")),
        ]

    def queryset(self, request, queryset):
        if self.value() == "fresh":
            return queryset.filter(confirmed_at__gt=stale_cutoff())
        if self.value() == "stale":
            return queryset.filter(confirmed_at__lte=stale_cutoff(), confirmed_at__gt=hide_cutoff())
        if self.value() == "expired":
            return queryset.filter(confirmed_at__lte=hide_cutoff())
        return queryset


class ListingPhotoInline(TabularInline):
    model = ListingPhoto
    extra = 0
    fields = ("preview", "image", "order", "is_processed")
    readonly_fields = ("preview", "is_processed")

    @admin.display(description=_("превью"))
    def preview(self, obj):
        if obj.pk and obj.image:
            return format_html('<img src="{}" style="height:60px;border-radius:4px">', obj.thumb_url)
        return ""


@admin.register(Listing)
class ListingAdmin(ModelAdmin):
    list_display = (
        "__str__",
        "price",
        "client_price_display",
        "district",
        "is_active",
        "confirmed_at",
        "trusted",
    )
    list_filter = (FreshnessFilter, "is_active", "product__category", "district", "dealer__is_trusted")
    search_fields = ("product__name", "grade__name", "dealer__company_name", "dealer__user__email")
    raw_id_fields = ("dealer",)
    readonly_fields = ("confirmed_at", "stale_notified_at", "hidden_notified_at", "created_at", "updated_at")
    inlines = [ListingPhotoInline]
    date_hierarchy = "confirmed_at"

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .with_client_price()
            .select_related("product__category", "grade", "dealer__user", "district")
        )

    @admin.display(description=_("наша цена"), ordering="client_price_value")
    def client_price_display(self, obj):
        return obj.client_price

    @admin.display(description=_("✅"), boolean=True, ordering="dealer__is_trusted")
    def trusted(self, obj):
        return obj.dealer.is_trusted
