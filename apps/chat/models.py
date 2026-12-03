"""
Чат клиента с нашей командой.

Правила платформы:
- у каждого снабженца и дилера ОДИН диалог — с нашей командой (менеджеры видят все диалоги);
- прямого чата снабженец ↔ дилер нет и быть не может: собеседник клиента — всегда команда;
- телефоны, email и мессенджеры в тексте маскируются при сохранении (`***`), исходный текст не хранится;
- сообщение может ссылаться на товар или заказ («контекст»), чтобы менеджер понимал, о чём речь.
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

MAX_MESSAGE_LENGTH = 4000


class ConversationKind(models.TextChoices):
    SUPPLIER = "supplier", _("Менеджер ↔ снабженец")
    DEALER = "dealer", _("Менеджер ↔ дилер")


class Conversation(models.Model):
    client = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat", verbose_name=_("клиент")
    )
    kind = models.CharField(_("тип"), max_length=16, choices=ConversationKind.choices, db_index=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="assigned_chats",
        verbose_name=_("ответственный менеджер"), limit_choices_to={"is_staff": True},
    )
    last_message_at = models.DateTimeField(_("последнее сообщение"), null=True, blank=True, db_index=True)
    client_read_at = models.DateTimeField(_("клиент прочитал"), null=True, blank=True)
    team_read_at = models.DateTimeField(_("команда прочитала"), null=True, blank=True)
    created_at = models.DateTimeField(_("создан"), auto_now_add=True)

    class Meta:
        verbose_name = _("диалог")
        verbose_name_plural = _("диалоги")
        ordering = ["-last_message_at", "-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.client}"

    @property
    def group_name(self) -> str:
        return f"chat_{self.pk}"

    def unread_for_client(self) -> int:
        qs = self.messages.filter(from_team=True)
        return (qs.filter(created_at__gt=self.client_read_at) if self.client_read_at else qs).count()

    def unread_for_team(self) -> int:
        qs = self.messages.filter(from_team=False)
        return (qs.filter(created_at__gt=self.team_read_at) if self.team_read_at else qs).count()


class Message(models.Model):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages", verbose_name=_("диалог")
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name=_("отправитель")
    )
    from_team = models.BooleanField(_("от команды"), default=False)
    text = models.TextField(_("текст (контакты замаскированы)"))
    listing = models.ForeignKey(
        "listings.Listing", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name=_("о товаре")
    )
    order = models.ForeignKey(
        "orders.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name=_("о заказе")
    )
    created_at = models.DateTimeField(_("отправлено"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = _("сообщение")
        verbose_name_plural = _("сообщения")
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.text[:60]
