"""
Админка пользователей и верификации.

В карточке профиля снабженца/дилера: документы (просмотр через приватную view),
чек-лист проверки, кнопки «Сохранить и подтвердить» / «Отклонить» (с причиной),
для дилера — чек-лист выезда на склад и выдача/снятие значка.

Паспортные данные, чек-лист и документы видят только те, у кого есть право на документы
(менеджеры — нет).
"""

from django.contrib import admin, messages
from unfold.admin import ModelAdmin, TabularInline
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from apps.audit.services import current_request

from . import services
from .documents import document_url
from .forms import RejectVerificationForm
from .models import DealerProfile, SupplierProfile, User, VerificationDocument, VerificationStatus
from .permissions import can_view_private_documents
from .verification import DEALER_CHECKLIST, SUPPLIER_CHECKLIST, WAREHOUSE_VISIT_CHECKLIST


def _names(checklist):
    return tuple(name for name, _label in checklist)


# --- Пользователи -----------------------------------------------------------------


class UserCreateForm(UserCreationForm):
    class Meta:
        model = User
        fields = ("email",)


class UserEditForm(UserChangeForm):
    class Meta:
        model = User
        fields = "__all__"


class VerificationDocumentInline(TabularInline):
    """Документы пользователя. Видна только тем, у кого есть право на просмотр документов."""

    model = VerificationDocument
    extra = 0
    can_delete = False
    fields = ("doc_type", "open_link", "original_name", "uploaded_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description=_("файл"))
    def open_link(self, obj):
        request = current_request()
        if request is None or not can_view_private_documents(request.user):
            return "—"
        url = document_url(obj, request.user)
        return format_html('<a href="{}" target="_blank" rel="noopener">{}</a>', url, _("Открыть"))


@admin.register(User)
class UserAdmin(DjangoUserAdmin, ModelAdmin):
    form = UserEditForm
    add_form = UserCreateForm
    change_password_form = AdminPasswordChangeForm
    ordering = ("-date_joined",)
    list_display = ("email", "get_full_name", "role", "phone", "is_staff", "is_active", "date_joined")
    list_filter = ("role", "is_staff", "is_active", "groups")
    search_fields = ("email", "first_name", "last_name", "phone")
    inlines = [VerificationDocumentInline]
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (_("Личные данные"), {"fields": ("first_name", "last_name", "phone", "role")}),
        (
            _("Права"),
            {
                "fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions"),
                "description": _(
                    "Менеджер: отметьте «Статус персонала» и добавьте в группу «Менеджер»."
                ),
            },
        ),
        (_("Даты"), {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "usable_password", "password1", "password2")}),
    )


# --- Профили и верификация ----------------------------------------------------------


class VerificationAdminMixin:
    """Общая логика админки профилей: документы и кнопки проверки."""

    change_form_template = "admin/accounts/profile_change_form.html"
    verification_fields = ("verification_status", "rejection_reason", "submitted_at", "reviewed_at", "reviewed_by")
    auto_check_fields = ("auto_check_display", "auto_check_message", "auto_checked_at")
    readonly_fields = verification_fields + auto_check_fields
    # Заголовки блоков, которые скрываются от сотрудников без права на документы
    private_fieldset_titles: tuple = ()
    list_filter = ("verification_status",)
    date_hierarchy = "submitted_at"
    list_select_related = ("user",)
    raw_id_fields = ("user",)

    @admin.display(description=_("телефон"))
    def user_phone(self, obj):
        return obj.user.phone

    @admin.display(description=_("имя"))
    def user_name(self, obj):
        return obj.user.get_full_name()

    @admin.display(description=_("онлайн-проверка"))
    def auto_check_display(self, obj):
        return obj.get_auto_check_status_display() if obj.auto_check_status else _("Не запускалась")

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if can_view_private_documents(request.user):
            return fieldsets
        hidden = {str(title) for title in self.private_fieldset_titles}
        return [fs for fs in fieldsets if str(fs[0]) not in hidden]

    def response_change(self, request, obj):
        """Кнопка «Сохранить и подтвердить»: чек-лист уже сохранён формой, теперь подтверждаем."""
        if "_approve" in request.POST:
            self._get_reviewable(request, obj.pk)
            try:
                services.approve_verification(obj, request.user)
            except services.VerificationError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.message_user(request, _("Верификация подтверждена."), messages.SUCCESS)
            return redirect(self._change_url(obj))
        return super().response_change(request, obj)

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        custom = [
            path(
                "<path:object_id>/approve/",
                self.admin_site.admin_view(require_POST(self.approve_view)),
                name="%s_%s_approve" % info,
            ),
            path(
                "<path:object_id>/reject/",
                self.admin_site.admin_view(self.reject_view),
                name="%s_%s_reject" % info,
            ),
        ]
        return custom + super().get_urls()

    def _get_reviewable(self, request, object_id):
        obj = get_object_or_404(self.model, pk=object_id)
        # подтверждать может только тот, кто видит документы и может менять профиль
        if not (self.has_change_permission(request, obj) and can_view_private_documents(request.user)):
            raise PermissionDenied
        return obj

    def _change_url(self, obj):
        info = obj._meta.app_label, obj._meta.model_name
        return reverse("admin:%s_%s_change" % info, args=[obj.pk])

    def approve_view(self, request, object_id):
        obj = self._get_reviewable(request, object_id)
        try:
            services.approve_verification(obj, request.user)
        except services.VerificationError as exc:
            self.message_user(request, str(exc), messages.ERROR)
        else:
            self.message_user(request, _("Верификация подтверждена."), messages.SUCCESS)
        return redirect(self._change_url(obj))

    def reject_view(self, request, object_id):
        obj = self._get_reviewable(request, object_id)
        form = RejectVerificationForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                services.reject_verification(obj, request.user, form.cleaned_data["reason"])
            except services.VerificationError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.message_user(request, _("Верификация отклонена."), messages.WARNING)
            return redirect(self._change_url(obj))
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": obj,
            "form": form,
            "title": _("Отклонить верификацию"),
        }
        return render(request, "admin/accounts/reject_verification.html", context)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        extra_context = extra_context or {}
        if obj is not None:
            can_docs = can_view_private_documents(request.user)
            extra_context.update(
                {
                    "can_view_documents": can_docs,
                    "documents": obj.user.verification_documents.all() if can_docs else [],
                    "can_review": can_docs
                    and self.has_change_permission(request, obj)
                    and obj.verification_status == VerificationStatus.PENDING,
                }
            )
        return super().change_view(request, object_id, form_url, extra_context)


@admin.register(SupplierProfile)
class SupplierProfileAdmin(VerificationAdminMixin, ModelAdmin):
    list_display = ("user", "user_name", "user_phone", "work_type", "company_name", "verification_status", "submitted_at")
    list_filter = ("verification_status", "work_type")
    search_fields = ("user__email", "user__first_name", "user__last_name", "user__phone", "company_name", "company_inn")
    readonly_fields = VerificationAdminMixin.readonly_fields + ("profile_full_name",)
    private_fieldset_titles = (_("Паспорт"), _("Чек-лист проверки"))
    fieldsets = (
        (None, {"fields": ("user", "work_type", "company_name", "company_inn", "company_address")}),
        (_("Паспорт"), {"fields": ("profile_full_name", "passport_full_name", "passport_number", "passport_expires_at")}),
        (
            _("Чек-лист проверки"),
            {
                "fields": _names(SUPPLIER_CHECKLIST),
                "description": _("Сверьте документы и отметьте все пункты, затем нажмите «Сохранить и подтвердить»."),
            },
        ),
        (_("Онлайн-проверка"), {"fields": VerificationAdminMixin.auto_check_fields}),
        (_("Верификация"), {"fields": VerificationAdminMixin.verification_fields}),
    )

    @admin.display(description=_("ФИО в профиле"))
    def profile_full_name(self, obj):
        return obj.user.get_full_name() or "—"


@admin.register(DealerProfile)
class DealerProfileAdmin(VerificationAdminMixin, ModelAdmin):
    list_display = ("company_name", "user", "user_phone", "district", "verification_status", "is_trusted", "submitted_at")
    list_filter = ("verification_status", "is_trusted", "district")
    search_fields = ("user__email", "user__phone", "company_name", "inn", "warehouse_address")
    readonly_fields = VerificationAdminMixin.readonly_fields + ("is_trusted", "trusted_at", "trusted_by")
    private_fieldset_titles = (_("Чек-лист проверки документов"),)
    fieldsets = (
        (None, {"fields": ("user", "legal_form", "company_name", "inn", "warehouse_address", "district")}),
        (
            _("Чек-лист проверки документов"),
            {
                "fields": _names(DEALER_CHECKLIST),
                "description": _("Сверьте свидетельство о госрегистрации с анкетой, затем «Сохранить и подтвердить»."),
            },
        ),
        (_("Онлайн-проверка"), {"fields": VerificationAdminMixin.auto_check_fields}),
        (_("Верификация"), {"fields": VerificationAdminMixin.verification_fields}),
        (
            _("Выезд на склад"),
            {
                "fields": _names(WAREHOUSE_VISIT_CHECKLIST) + ("visited_at", "visit_notes"),
                "description": _("Значок выдаётся только подтверждённому дилеру при полностью отмеченном чек-листе выезда."),
            },
        ),
        (_("Значок «Проверенный дилер»"), {"fields": ("is_trusted", "trusted_at", "trusted_by")}),
    )

    def response_change(self, request, obj):
        """Кнопка «Сохранить и выдать значок»: чек-лист выезда уже сохранён формой."""
        if "_trust" in request.POST:
            try:
                services.grant_trusted_badge(obj, request.user)
            except services.VerificationError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.message_user(request, _("Значок «Проверенный дилер» выдан."), messages.SUCCESS)
            return redirect(self._change_url(obj))
        return super().response_change(request, obj)

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        custom = [
            path(
                "<path:object_id>/trust/",
                self.admin_site.admin_view(require_POST(self.trust_view)),
                name="%s_%s_trust" % info,
            ),
            path(
                "<path:object_id>/untrust/",
                self.admin_site.admin_view(require_POST(self.untrust_view)),
                name="%s_%s_untrust" % info,
            ),
        ]
        return custom + super().get_urls()

    def _get_changeable(self, request, object_id):
        obj = get_object_or_404(DealerProfile, pk=object_id)
        if not self.has_change_permission(request, obj):
            raise PermissionDenied
        return obj

    def trust_view(self, request, object_id):
        obj = self._get_changeable(request, object_id)
        try:
            services.grant_trusted_badge(obj, request.user)
        except services.VerificationError as exc:
            self.message_user(request, str(exc), messages.ERROR)
        else:
            self.message_user(request, _("Значок «Проверенный дилер» выдан."), messages.SUCCESS)
        return redirect(self._change_url(obj))

    def untrust_view(self, request, object_id):
        obj = self._get_changeable(request, object_id)
        services.revoke_trusted_badge(obj, request.user)
        self.message_user(request, _("Значок снят."), messages.WARNING)
        return redirect(self._change_url(obj))

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        extra_context = extra_context or {}
        if obj is not None:
            can_change = self.has_change_permission(request, obj)
            extra_context["can_manage_badge"] = can_change
            extra_context["can_grant_badge"] = can_change and obj.is_verified and not obj.is_trusted
        return super().change_view(request, object_id, form_url, extra_context)


admin.site.site_header = _("OYANDASOZ — администрирование")
admin.site.site_title = _("OYANDASOZ")
admin.site.index_title = _("Управление платформой")
