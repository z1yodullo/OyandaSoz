"""
Этап 5 панели: «Товары и справочник» (справочник, товары дилеров по срокам, предложения дилеров, картинки)
и «Чаты» в панели. Права: менеджер — только просмотр справочника и чаты; модератор — правка справочника,
без чатов и без цены дилера.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import CatalogSuggestion, Category, Grade, Product
from apps.chat import services as chat_services
from apps.chat.models import Message
from apps.core.models import PlatformSettings
from apps.notifications.models import Notification

from .factories import CategoryFactory, ListingFactory, ProductFactory, UnitFactory, verified_dealer_profile

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = Decimal("10")
    s.save()


# --- Справочник: права ----------------------------------------------------------------------------


def test_catalog_view_for_manager_edit_for_moderator(client, manager, moderator):
    category = CategoryFactory(name="Цемент")
    client.force_login(manager)
    assert client.get(reverse("panel:catalog")).status_code == 200
    assert client.get(reverse("panel:catalog_products")).status_code == 200
    html = client.get(reverse("panel:catalog")).content.decode()
    assert "Только просмотр" in html and reverse("panel:catalog_category_new") not in html
    assert client.get(reverse("panel:catalog_category_new")).status_code == 403
    assert client.post(reverse("panel:catalog_category", args=[category.pk]), {"name": "X"}).status_code == 403

    client.force_login(moderator)
    response = client.post(reverse("panel:catalog_category_new"), {"name": "Арматура", "order": 1, "is_active": "on"})
    assert response.status_code == 302
    created = Category.objects.get(name="Арматура")
    assert created.slug == "арматура"  # адрес из названия


def test_markup_not_editable_in_catalog_section(client, moderator):
    category = CategoryFactory(markup_percent=Decimal("15"))
    client.force_login(moderator)
    client.post(reverse("panel:catalog_category", args=[category.pk]),
                {"name": category.name, "slug": category.slug, "order": 0, "is_active": "on", "markup_percent": "99"})
    category.refresh_from_db()
    assert category.markup_percent == Decimal("15")  # наценка — только в «Настройках» (суперадмин)


def test_product_and_grades(client, moderator, manager):
    category = CategoryFactory()
    unit = UnitFactory()
    client.force_login(moderator)
    url = reverse("panel:catalog_product_new")
    assert 'value="Кирпич М150"' in client.get(url, {"category": category.pk, "name": "Кирпич М150"}).content.decode()
    client.post(url, {"category": category.pk, "name": "Кирпич", "unit": unit.pk, "order": 0, "is_active": "on"})
    product = Product.objects.get(name="Кирпич")

    client.post(reverse("panel:catalog_grade_add", args=[product.pk]), {"name": "М150", "order": 1})
    client.post(reverse("panel:catalog_grade_add", args=[product.pk]), {"name": "м150", "order": 2})  # дубль
    grade = Grade.objects.get(product=product)
    client.post(reverse("panel:catalog_grade_toggle", args=[grade.pk]))
    grade.refresh_from_db()
    assert not grade.is_active

    # менеджер видит товар, но форма только для чтения и POST запрещён
    client.force_login(manager)
    html = client.get(reverse("panel:catalog_product", args=[product.pk])).content.decode()
    assert "Только просмотр" in html and "disabled" in html
    assert client.post(reverse("panel:catalog_product", args=[product.pk]), {"name": "Y"}).status_code == 403
    assert client.post(reverse("panel:catalog_grade_add", args=[product.pk]), {"name": "Z"}).status_code == 403


# --- Товары дилеров -------------------------------------------------------------------------------


def test_listing_tabs_and_dealer_price_visibility(client, manager, moderator):
    fresh = ListingFactory(price=Decimal("100"))
    soon = ListingFactory(price=Decimal("200"), confirmed_at=timezone.now() - timedelta(days=6))
    hidden = ListingFactory(price=Decimal("300"), confirmed_at=timezone.now() - timedelta(days=8))

    client.force_login(manager)
    ctx = client.get(reverse("panel:catalog_listings"), {"tab": "soon"}).context
    assert [listing.pk for listing in ctx["page"]] == [soon.pk]
    assert ctx["counts"] == {"soon": 1, "hidden": 1}
    assert [x.pk for x in client.get(reverse("panel:catalog_listings"), {"tab": "hidden"}).context["page"]] == [hidden.pk]
    visible = {x.pk for x in client.get(reverse("panel:catalog_listings")).context["page"]}
    assert visible == {fresh.pk, soon.pk}
    html = client.get(reverse("panel:catalog_listings")).content.decode()
    assert "Цена дилера" in html and "110\xa0сом." in html  # наша цена 100 + 10%

    client.force_login(moderator)
    html = client.get(reverse("panel:catalog_listings")).content.decode()
    assert "Цена дилера" not in html and "110\xa0сом." in html


def test_dashboard_stale_card_links_to_soon_tab(client, manager):
    ListingFactory(confirmed_at=timezone.now() - timedelta(days=6))
    client.force_login(manager)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert reverse("panel:catalog_listings") + "?tab=soon" in html


# --- Предложения дилеров в справочник -------------------------------------------------------------


def test_suggestion_review_notifies_dealer(client, moderator, manager):
    dealer = verified_dealer_profile().user
    suggestion = CatalogSuggestion.objects.create(
        author=dealer, category=CategoryFactory(), proposed_product="Пеноблок", proposed_unit="шт"
    )
    client.force_login(manager)
    url = reverse("panel:catalog_suggestion_review", args=[suggestion.pk])
    assert client.post(url, {"decision": "accepted"}).status_code == 403

    client.force_login(moderator)
    html = client.get(reverse("panel:catalog_suggestions")).content.decode()
    assert "Пеноблок" in html and "Создать товар" in html
    client.post(url, {"decision": "rejected", "comment": "Уже есть под другим названием"})
    suggestion.refresh_from_db()
    assert suggestion.status == CatalogSuggestion.Status.REJECTED
    assert Notification.objects.filter(recipient=dealer, text__contains="Уже есть").exists()


# --- Картинки-примеры -----------------------------------------------------------------------------


def test_images_page_and_rights(client, manager, moderator):
    ProductFactory()
    client.force_login(manager)
    assert client.get(reverse("panel:catalog_images")).status_code == 200
    assert client.post(reverse("panel:catalog_images_missing")).status_code == 403
    client.force_login(moderator)
    response = client.post(reverse("panel:catalog_images_missing"))  # без ключа — SVG-заглушки, бесплатно
    assert response.status_code == 302
    html = client.get(reverse("panel:catalog_images")).content.decode()
    assert "Перегенерировать" in html


# --- Чаты в панели --------------------------------------------------------------------------------


def test_chats_in_panel_unread_first(client, manager, supplier, dealer):
    read = chat_services.conversation_for(dealer)
    chat_services.post_message(read, dealer, "Старое сообщение")
    chat_services.mark_read(read, manager)
    unread = chat_services.conversation_for(supplier)
    chat_services.post_message(unread, supplier, "Нужен цемент")
    # прочитанный диалог написан позже, но непрочитанный — выше
    chat_services.post_message(read, manager, "Ответ")

    client.force_login(manager)
    page = client.get(reverse("panel:chats")).context["page"]
    assert [c.pk for c in page][0] == unread.pk


def test_manager_replies_from_panel_masked(client, manager, supplier):
    conversation = chat_services.conversation_for(supplier)
    client.force_login(manager)
    html = client.get(reverse("panel:chat_detail", args=[conversation.pk])).content.decode()
    assert 'id="chat-log"' in html and "js/chat.js" in html
    client.post(reverse("panel:chat_detail", args=[conversation.pk]), {"text": "Звоните +992 93 555 66 77"})
    message = Message.objects.get(conversation=conversation)
    assert message.from_team and "555" not in message.text


def test_moderator_has_no_chats(client, moderator, supplier):
    conversation = chat_services.conversation_for(supplier)
    client.force_login(moderator)
    assert client.get(reverse("panel:chats")).status_code == 403
    assert client.get(reverse("panel:chat_detail", args=[conversation.pk])).status_code == 403
    assert not chat_services.can_access(moderator, conversation)  # и WebSocket не подключится
    with pytest.raises(chat_services.ChatError):
        chat_services.post_message(conversation, moderator, "Привет")


def test_old_team_chat_urls_redirect(client, manager, supplier):
    conversation = chat_services.conversation_for(supplier)
    client.force_login(manager)
    response = client.get(reverse("chat:team_detail", args=[conversation.pk]), {"order": "5"})
    assert response["Location"] == reverse("panel:chat_detail", args=[conversation.pk]) + "?order=5"
