from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(ModelAdmin):
    """Журнал только для чтения: добавлять, менять и удалять записи нельзя никому."""

    list_display = ("created_at", "actor_email", "action", "object_repr", "ip")
    list_filter = ("action", "created_at")
    search_fields = ("actor_email", "object_repr", "object_id", "ip")
    date_hierarchy = "created_at"
    list_per_page = 50

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser
