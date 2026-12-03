"""Архив диалогов в админке (только просмотр). Работают с чатом на сайте: /team/chats/."""

from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline
from django.urls import reverse

from .models import Conversation, Message


class MessageInline(TabularInline):
    model = Message
    extra = 0
    can_delete = False
    fields = ("created_at", "sender", "from_team", "text", "listing", "order")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Conversation)
class ConversationAdmin(ModelAdmin):
    list_display = ("client", "kind", "assigned_to", "last_message_at")
    list_filter = ("kind", "assigned_to")
    search_fields = ("client__email", "client__first_name", "client__last_name")
    readonly_fields = ("client", "kind", "last_message_at", "client_read_at", "team_read_at", "created_at")
    fields = ("client", "kind", "assigned_to", "last_message_at", "client_read_at", "team_read_at", "created_at")
    inlines = [MessageInline]

    def has_add_permission(self, request):
        return False

    def view_on_site(self, obj):
        return reverse("panel:chat_detail", args=[obj.pk])

