from django.contrib import admin
from unfold.admin import ModelAdmin
from django.shortcuts import redirect
from django.urls import reverse

from .models import District, PlatformSettings


@admin.register(District)
class DistrictAdmin(ModelAdmin):
    list_display = ("name", "order", "is_active")
    list_editable = ("order", "is_active")


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(ModelAdmin):
    """Синглтон: из списка сразу открываем единственную запись."""

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = PlatformSettings.load()
        return redirect(reverse("admin:core_platformsettings_change", args=[obj.pk]))


# --- Сторонние модели в оформлении unfold (группы, расписание Celery Beat) -----------------------

from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin  # noqa: E402
from django.contrib.auth.models import Group  # noqa: E402
from django_celery_beat import admin as beat_admin  # noqa: E402
from django_celery_beat.models import (  # noqa: E402
    ClockedSchedule,
    CrontabSchedule,
    IntervalSchedule,
    PeriodicTask,
    SolarSchedule,
)

admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, ModelAdmin):
    pass


for _model, _base in (
    (PeriodicTask, beat_admin.PeriodicTaskAdmin),
    (CrontabSchedule, beat_admin.CrontabScheduleAdmin),
    (ClockedSchedule, beat_admin.ClockedScheduleAdmin),
    (IntervalSchedule, beat_admin.IntervalScheduleAdmin),
    (SolarSchedule, beat_admin.SolarScheduleAdmin),
):
    if admin.site.is_registered(_model):
        admin.site.unregister(_model)
    admin.site.register(_model, type(f"Unfold{_model.__name__}Admin", (_base, ModelAdmin), {}))
