from django.contrib import admin, messages
from unfold.admin import ModelAdmin, TabularInline
from django.utils.translation import gettext_lazy as _

from . import services
from .models import CatalogSuggestion, Category, Grade, Product, Unit


@admin.register(Unit)
class UnitAdmin(ModelAdmin):
    list_display = ("name", "short_name")


class ProductInline(TabularInline):
    model = Product
    extra = 0
    fields = ("name", "unit", "order", "is_active")
    show_change_link = True


@admin.register(Category)
class CategoryAdmin(ModelAdmin):
    list_display = ("name", "icon", "order", "markup_percent", "is_active")
    list_editable = ("icon", "order", "markup_percent", "is_active")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [ProductInline]


class GradeInline(TabularInline):
    model = Grade
    extra = 1
    fields = ("name", "order", "is_active")


@admin.register(Product)
class ProductAdmin(ModelAdmin):
    list_display = ("name", "category", "unit", "grades_list", "image_query", "is_active")
    fields = ("category", "name", "unit", "order", "is_active", "image_query", "photo_ids")
    list_filter = ("category", "is_active")
    list_editable = ("image_query", "is_active")
    search_fields = ("name", "grades__name", "image_query")
    list_select_related = ("category", "unit")
    inlines = [GradeInline]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("grades")

    @admin.display(description=_("марки"))
    def grades_list(self, obj):
        return ", ".join(g.name for g in obj.grades.all())


@admin.register(CatalogSuggestion)
class CatalogSuggestionAdmin(ModelAdmin):
    list_display = ("__str__", "category", "proposed_unit", "author", "status", "created_at")
    list_filter = ("status", "category")
    search_fields = ("proposed_product", "proposed_grade", "author__email")
    readonly_fields = ("author", "created_at", "reviewed_at")
    actions = ["mark_accepted", "mark_rejected"]

    @admin.action(description=_("Отметить: позиция добавлена (уведомить дилера)"))
    def mark_accepted(self, request, queryset):
        for s in queryset:
            services.review_suggestion(s, CatalogSuggestion.Status.ACCEPTED)
        self.message_user(request, _("Готово. Не забудьте завести позицию в справочнике."), messages.SUCCESS)

    @admin.action(description=_("Отклонить (уведомить дилера)"))
    def mark_rejected(self, request, queryset):
        for s in queryset:
            services.review_suggestion(s, CatalogSuggestion.Status.REJECTED)
        self.message_user(request, _("Предложения отклонены."), messages.WARNING)


# --- Картинки-примеры для справочника --------------------------------------------------------

from django.conf import settings  # noqa: E402
from django.core.exceptions import PermissionDenied  # noqa: E402
from django.shortcuts import get_object_or_404, redirect  # noqa: E402
from django.urls import path, reverse  # noqa: E402
from django.utils import timezone  # noqa: E402
from django.utils.html import format_html  # noqa: E402
from django.views.decorators.http import require_POST  # noqa: E402

from .imagegen import ImageGenerator, build_prompt, iter_positions, month_usage  # noqa: E402
from .models import CatalogImage, ImageGenerationLog, PromptTemplate  # noqa: E402
from .tasks import generate_position_image  # noqa: E402

BULK_LIMIT = 20  # кнопка «сгенерировать недостающие» — не больше 20 за раз (контроль расходов)


@admin.register(PromptTemplate)
class PromptTemplateAdmin(ModelAdmin):
    list_display = ("category", "packaging", "example_prompt")
    readonly_fields = ("example_prompt",)
    fields = ("category", "packaging", "template", "example_prompt")

    @admin.display(description=_("пример промпта"))
    def example_prompt(self, obj):
        product = obj.category.products.filter(is_active=True).select_related("category", "unit").first() if obj.pk else None
        if product is None:
            return "—"
        return build_prompt(product, product.grades.filter(is_active=True).first())


@admin.register(CatalogImage)
class CatalogImageAdmin(ModelAdmin):
    change_list_template = "admin/catalog/catalogimage/change_list.html"
    change_form_template = "admin/catalog/catalogimage/change_form.html"
    list_display = ("preview", "product", "grade", "source", "credit_display", "created_at")
    list_filter = ("source", "provider", "product__category")
    search_fields = ("product__name", "grade__name", "prompt")
    list_select_related = ("product", "grade")
    readonly_fields = ("preview_large", "product", "grade", "source", "provider", "prompt",
                       "author", "license", "source_link", "created_at")
    fields = readonly_fields
    actions = ["regenerate"]

    def has_add_permission(self, request):
        return False  # картинки создаёт генератор

    @admin.display(description=_("картинка"))
    def preview(self, obj):
        return format_html('<img src="{}" style="height:56px;width:56px;object-fit:cover;border-radius:6px">', obj.image.url)

    @admin.display(description=_("автор, лицензия"))
    def credit_display(self, obj):
        return obj.credit or "—"

    @admin.display(description=_("оригинал"))
    def source_link(self, obj):
        if not obj.source_url:
            return "—"
        return format_html('<a href="{}" target="_blank" rel="noopener">{}</a>', obj.source_url, obj.source_url)

    @admin.display(description=_("картинка"))
    def preview_large(self, obj):
        return format_html('<img src="{}" style="max-width:420px;border-radius:8px;border:1px solid #ddd">', obj.image.url)

    @admin.action(description=_("Перегенерировать (в фоне)"))
    def regenerate(self, request, queryset):
        n = 0
        for image in queryset:
            generate_position_image.delay(image.product_id, image.grade_id, True)
            n += 1
        self.message_user(request, _("Поставлено в очередь: %(n)s. Обновите страницу через минуту.") % {"n": n})

    def get_urls(self):
        return [
            path("generate-missing/", self.admin_site.admin_view(require_POST(self.generate_missing_view)),
                 name="catalog_catalogimage_generate_missing"),
            path("<path:object_id>/regenerate/", self.admin_site.admin_view(require_POST(self.regenerate_view)),
                 name="catalog_catalogimage_regenerate"),
        ] + super().get_urls()

    def _check_change(self, request):
        if not self.has_change_permission(request):
            raise PermissionDenied

    def regenerate_view(self, request, object_id):
        self._check_change(request)
        image = get_object_or_404(CatalogImage, pk=object_id)
        generate_position_image.delay(image.product_id, image.grade_id, True)
        self.message_user(request, _("Перегенерация поставлена в очередь. Обновите страницу через минуту."))
        return redirect(reverse("admin:catalog_catalogimage_change", args=[image.pk]))

    def generate_missing_view(self, request):
        self._check_change(request)
        generator = ImageGenerator()
        positions = list(iter_positions(missing_only=True, real_only=generator.is_configured))[:BULK_LIMIT]
        for product, grade in positions:
            generate_position_image.delay(product.pk, grade.pk if grade else None)
        self.message_user(request, _("Поставлено в очередь: %(n)s позиций.") % {"n": len(positions)})
        return redirect(reverse("admin:catalog_catalogimage_changelist"))

    def changelist_view(self, request, extra_context=None):
        generator = ImageGenerator()
        start = timezone.localdate().replace(day=1)
        month_logs = ImageGenerationLog.objects.filter(created_at__date__gte=start)
        extra_context = {
            **(extra_context or {}),
            "img_configured": generator.is_configured,
            "img_provider": generator.provider.name if generator.is_configured else "",
            "img_paid": generator.is_configured and generator.provider.is_paid,
            "img_month_total": month_usage(),
            "img_month_ok": month_logs.filter(success=True).count(),
            "img_month_failed": month_logs.filter(success=False).count(),
            "img_limit": settings.IMAGE_MONTHLY_LIMIT,
            "img_missing": sum(1 for _p in iter_positions(missing_only=True, real_only=generator.is_configured)),
            "img_bulk_limit": BULK_LIMIT,
        }
        return super().changelist_view(request, extra_context)


@admin.register(ImageGenerationLog)
class ImageGenerationLogAdmin(ModelAdmin):
    list_display = ("created_at", "product", "grade", "provider", "success", "short_error")
    list_filter = ("success", "provider", "created_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description=_("ошибка"))
    def short_error(self, obj):
        return obj.error[:120]
