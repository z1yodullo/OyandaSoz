"""Этап 5: чат с командой (WebSocket), маскировка контактов, уведомления в реальном времени."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse

from apps.chat import services
from apps.chat.models import Conversation, ConversationKind, Message
from apps.notifications.models import Notification, NotificationKind
from apps.notifications.services import notify
from config.routing import websocket_urlpatterns

from .factories import ListingFactory, StaffFactory, verified_supplier


def _chat_manager(**kwargs):
    """Сотрудник с ролью «Менеджер» (чаты ведут только сотрудники с разделом «Чаты»)."""
    from django.contrib.auth.models import Group
    from django.core.management import call_command

    from apps.accounts.roles import MANAGER_GROUP

    call_command("setup_roles", stdout=None)
    user = StaffFactory(**kwargs)
    user.groups.add(Group.objects.get(name=MANAGER_GROUP))
    return user

pytestmark = pytest.mark.django_db

ws_app = URLRouter(websocket_urlpatterns)


# --- Диалоги и доступ ------------------------------------------------------------------------


def test_one_conversation_per_client(supplier, dealer):
    a = services.conversation_for(supplier)
    assert services.conversation_for(supplier) == a and a.kind == ConversationKind.SUPPLIER
    assert services.conversation_for(dealer).kind == ConversationKind.DEALER
    with pytest.raises(services.ChatError):
        services.conversation_for(StaffFactory())


def test_access_rules(supplier, dealer, manager):
    conversation = services.conversation_for(supplier)
    assert services.can_access(supplier, conversation)
    assert services.can_access(manager, conversation)
    assert not services.can_access(dealer, conversation)  # дилер НЕ видит чат снабженца
    with pytest.raises(services.ChatError):
        services.post_message(conversation, dealer, "привет")


def test_client_page_and_foreign_team_pages(client, supplier, dealer):
    client.force_login(supplier)
    assert client.get(reverse("chat:client")).status_code == 200
    conversation = Conversation.objects.get(client=supplier)
    client.force_login(dealer)
    # клиент не открывает страницы команды
    assert client.get(reverse("chat:team_detail", args=[conversation.pk])).status_code == 403
    assert client.get(reverse("chat:team_list")).status_code == 403


def test_staff_redirected_to_team_list(client, manager):
    client.force_login(manager)
    assert client.get(reverse("chat:client"))["Location"] == reverse("panel:chats")
    # старые адреса команды ведут в панель
    assert client.get(reverse("chat:team_list"))["Location"] == reverse("panel:chats")


# --- Сообщения --------------------------------------------------------------------------------


def test_contacts_masked_on_save(supplier):
    conversation = services.conversation_for(supplier)
    msg = services.post_message(conversation, supplier, "Мой номер +992 90 123-45-67, почта a@b.tj, телеграм @stroyboss")
    assert "123-45-67" not in msg.text and "a@b.tj" not in msg.text and "stroyboss" not in msg.text
    assert msg.text.count("***") == 3
    assert Message.objects.get().text == msg.text  # исходный текст не хранится


def test_team_messages_masked_too(supplier, manager):
    conversation = services.conversation_for(supplier)
    msg = services.post_message(conversation, manager, "Звоните дилеру 901234567")
    assert "901234567" not in msg.text


def test_empty_and_too_long(supplier):
    conversation = services.conversation_for(supplier)
    for text in ("   ", "x" * 4001):
        with pytest.raises(services.ChatError):
            services.post_message(conversation, supplier, text)


def test_context_listing_and_order_validated(supplier):
    from apps.orders import services as order_services

    user = verified_supplier()
    conversation = services.conversation_for(user)
    visible = ListingFactory(price=Decimal("100"))
    hidden = ListingFactory(is_active=False)
    msg = services.post_message(conversation, user, "о товаре", listing_id=visible.pk)
    assert msg.listing == visible
    assert services.post_message(conversation, user, "скрытый", listing_id=hidden.pk).listing is None

    mine = order_services.create_order(user, visible, quantity=Decimal("1"), delivery_address="Душанбе")
    other_user = verified_supplier()
    foreign = order_services.create_order(other_user, visible, quantity=Decimal("1"), delivery_address="Душанбе")
    assert services.post_message(conversation, user, "заказ", order_id=mine.pk).order == mine
    assert services.post_message(conversation, user, "чужой", order_id=foreign.pk).order is None


def test_dealer_order_context(dealer):
    from apps.orders import services as order_services

    from .factories import make_verified

    make_verified(dealer)
    listing = ListingFactory(dealer=dealer.dealer_profile)
    order = order_services.create_order(verified_supplier(), listing, quantity=Decimal("1"), delivery_address="x")
    conversation = services.conversation_for(dealer)
    assert services.post_message(conversation, dealer, "по заказу", order_id=order.pk).order == order


def test_http_fallback_post_and_context_chip(client):
    user = verified_supplier()
    listing = ListingFactory()
    client.force_login(user)
    page = client.get(reverse("chat:client"), {"listing": listing.pk}).content.decode()
    assert f'name="listing" value="{listing.pk}"' in page
    client.post(reverse("chat:client"), {"text": "Есть ли доставка?", "listing": listing.pk})
    msg = Message.objects.get()
    assert msg.listing == listing and not msg.from_team


# --- Уведомления, прочтение, ответственный -------------------------------------------------------


def test_team_notified_once_until_read(supplier, manager):
    other = _chat_manager()
    no_chats = StaffFactory()  # сотрудник без раздела «Чаты» уведомлений не получает
    conversation = services.conversation_for(supplier)
    services.post_message(conversation, supplier, "Здравствуйте")
    services.post_message(conversation, supplier, "Есть цемент?")
    chat_notes = Notification.objects.filter(kind=NotificationKind.CHAT)
    assert chat_notes.filter(recipient=manager).count() == 1
    assert chat_notes.filter(recipient=other).count() == 1
    assert not chat_notes.filter(recipient=no_chats).exists()
    assert chat_notes.filter(recipient=manager).first().url == reverse("panel:chat_detail", args=[conversation.pk])

    # менеджер ответил — стал ответственным; дальше уведомления только ему
    services.post_message(conversation, manager, "Есть, М500")
    conversation.refresh_from_db()
    assert conversation.assigned_to == manager
    assert Notification.objects.filter(recipient=supplier, kind=NotificationKind.CHAT).count() == 1
    services.post_message(conversation, supplier, "Сколько стоит?")
    assert chat_notes.filter(recipient=manager).count() == 2
    assert chat_notes.filter(recipient=other).count() == 1


def test_unread_counts_and_mark_read(client, supplier, manager):
    conversation = services.conversation_for(supplier)
    services.post_message(conversation, supplier, "Вопрос")
    assert conversation.unread_for_team() == 1
    assert services.unread_conversations_for_team().count() == 1
    client.force_login(manager)
    assert client.get(reverse("panel:chats")).context["chat_unread_count"] == 1
    client.get(reverse("panel:chat_detail", args=[conversation.pk]))
    conversation.refresh_from_db()
    assert conversation.unread_for_team() == 0

    services.post_message(conversation, manager, "Ответ")
    client.force_login(supplier)
    assert client.get(reverse("listings:catalog")).context["chat_unread_count"] == 1


def test_client_sees_manager_label_not_name(client, supplier):
    manager = _chat_manager(first_name="Фарход", last_name="Секретов")
    conversation = services.conversation_for(supplier)
    services.post_message(conversation, manager, "Добрый день")
    client.force_login(supplier)
    html = client.get(reverse("chat:client")).content.decode()
    assert "Менеджер" in html and "Секретов" not in html


def test_assign_button(client, supplier, manager):
    conversation = services.conversation_for(supplier)
    client.force_login(manager)
    client.post(reverse("panel:chat_assign", args=[conversation.pk]))
    conversation.refresh_from_db()
    assert conversation.assigned_to == manager


def test_manager_role_has_chat_view_permissions(manager):
    assert manager.has_perm("chat.view_conversation")
    assert not manager.has_perm("chat.delete_message")


# --- WebSocket --------------------------------------------------------------------------------------


def _communicator(path, user):
    communicator = WebsocketCommunicator(ws_app, path)
    communicator.scope["user"] = user
    return communicator


@pytest.mark.django_db(transaction=True)
def test_ws_rejects_anonymous_and_strangers(supplier, dealer):
    conversation = services.conversation_for(supplier)

    async def run():
        for user in (AnonymousUser(), dealer):
            comm = _communicator(f"/ws/chat/{conversation.pk}/", user)
            connected, _code = await comm.connect()
            assert not connected
        comm = _communicator("/ws/notifications/", AnonymousUser())
        connected, _code = await comm.connect()
        assert not connected

    async_to_sync(run)()


@pytest.mark.django_db(transaction=True)
def test_ws_message_delivered_to_both_sides_masked(supplier):
    manager = _chat_manager(first_name="Фарход", last_name="Секретов")
    conversation = services.conversation_for(supplier)
    path = f"/ws/chat/{conversation.pk}/"

    async def run():
        client_ws = _communicator(path, supplier)
        team_ws = _communicator(path, manager)
        assert (await client_ws.connect())[0]
        assert (await team_ws.connect())[0]

        await client_ws.send_json_to({"type": "message", "text": "Позвоните +992 93 555 66 77"})
        for comm in (client_ws, team_ws):
            data = await comm.receive_json_from(timeout=5)
            assert data["type"] == "message"
            assert "555 66 77" not in data["html"] and "***" in data["html"]

        await team_ws.send_json_to({"type": "message", "text": "Перезвоню"})
        to_client = await client_ws.receive_json_from(timeout=5)
        to_team = await team_ws.receive_json_from(timeout=5)
        assert "Менеджер" in to_client["html"] and "Секретов" not in to_client["html"]
        assert "justify-end" in to_team["html"]  # своё сообщение — справа

        await client_ws.send_json_to({"type": "message", "text": "   "})
        error = await client_ws.receive_json_from(timeout=5)
        assert error["type"] == "error"

        await client_ws.disconnect()
        await team_ws.disconnect()

    async_to_sync(run)()
    assert Message.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_ws_html_is_escaped(supplier):
    conversation = services.conversation_for(supplier)

    async def run():
        comm = _communicator(f"/ws/chat/{conversation.pk}/", supplier)
        await comm.connect()
        await comm.send_json_to({"type": "message", "text": "<script>alert(1)</script>"})
        data = await comm.receive_json_from(timeout=5)
        assert "<script>" not in data["html"] and "&lt;script&gt;" in data["html"]
        await comm.disconnect()

    async_to_sync(run)()


@pytest.mark.django_db(transaction=True)
def test_ws_notification_push(supplier):
    async def run():
        comm = _communicator("/ws/notifications/", supplier)
        assert (await comm.connect())[0]
        from channels.db import database_sync_to_async

        await database_sync_to_async(notify)(supplier, NotificationKind.ORDER, "Заказ согласован", "Внесите предоплату", url="/orders/")
        data = await comm.receive_json_from(timeout=5)
        assert data == {
            "type": "notification", "kind": "order", "title": "Заказ согласован",
            "text": "Внесите предоплату", "url": "/orders/", "unread": 1,
        }
        await comm.disconnect()

    async_to_sync(run)()


def test_broadcast_failure_does_not_break_saving(supplier, django_capture_on_commit_callbacks, monkeypatch):
    layer = get_channel_layer()

    async def boom(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(layer, "group_send", boom)
    conversation = services.conversation_for(supplier)
    with django_capture_on_commit_callbacks(execute=True):
        services.post_message(conversation, supplier, "Сообщение")
    assert Message.objects.count() == 1
