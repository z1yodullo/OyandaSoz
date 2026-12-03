"""
Этап 2 панели: роли и меню по правам, доступ к разделам на сервере, дашборд (карточки, цифры, графики),
глобальный поиск, счётчики (JSON и WebSocket), цена дилера по праву.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.accounts.adapters import AccountAdapter
from apps.accounts.models import VerificationStatus
from apps.accounts.permissions import can_view_dealer_price
from config.routing import websocket_urlpatterns
from apps.orders import services as order_services
from apps.orders.models import Order, OrderStatus
from apps.panel import services as panel_services
from apps.panel.sections import SECTIONS, menu_for

from .factories import ListingFactory, StaffFactory, SupplierFactory, verified_supplier

pytestmark = pytest.mark.django_db

SECTION_KEYS = [s.key for s in SECTIONS]

# кто какие разделы видит (решение заказчика)
ACCESS = {
    "superuser": set(SECTION_KEYS),
    "manager": {"dashboard", "orders", "demands", "claims", "chats", "finance", "users", "dealers", "catalog"},
    "moderator": {"dashboard", "verification", "users", "dealers", "catalog"},
}


@pytest.fixture
def staff_by_role(superuser, manager, moderator):
    return {"superuser": superuser, "manager": manager, "moderator": moderator}


def _order(status=None, quantity="10", price="100"):
    order = order_services.create_order(
        verified_supplier(), ListingFactory(price=Decimal(price)), quantity=Decimal(quantity), delivery_address="Душанбе"
    )
    if status:
        Order.objects.filter(pk=order.pk).update(status=status)
    return order


# --- Меню и доступ --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["superuser", "manager", "moderator"])
def test_menu_shows_only_own_sections(role, staff_by_role):
    assert {s.key for s in menu_for(staff_by_role[role])} == ACCESS[role]


@pytest.mark.parametrize("role", ["superuser", "manager", "moderator"])
@pytest.mark.parametrize("section", SECTION_KEYS)
def test_section_access_checked_on_server(client, staff_by_role, role, section):
    client.force_login(staff_by_role[role])
    response = client.get(reverse(f"panel:{section}"))
    assert response.status_code == (200 if section in ACCESS[role] else 403)


def test_manager_has_no_settings_and_moderator_has_no_finance(client, manager, moderator):
    client.force_login(manager)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert reverse("panel:settings") not in html and reverse("panel:verification") not in html
    assert client.get(reverse("panel:settings")).status_code == 403
    client.force_login(moderator)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert reverse("panel:finance") not in html and reverse("panel:orders") not in html
    assert client.get(reverse("panel:finance")).status_code == 403


def test_clients_and_anonymous_have_no_panel(client, supplier, dealer):
    response = client.get(reverse("panel:dashboard"))
    assert response.status_code == 302 and reverse("account_login") in response["Location"]
    for user in (supplier, dealer):
        client.force_login(user)
        assert client.get(reverse("panel:dashboard")).status_code == 404
        assert client.get(reverse("panel:search"), {"q": "test"}).status_code == 404
        assert client.get(reverse("panel:counters")).status_code == 404


def test_staff_without_role_has_no_panel(client):
    client.force_login(StaffFactory())  # сотрудник без группы
    assert client.get(reverse("panel:dashboard")).status_code == 403
    assert client.get(reverse("panel:search")).status_code == 404


def test_staff_login_redirects_to_panel(manager, supplier):
    request = RequestFactory().get("/")
    request.user = manager
    assert AccountAdapter().get_login_redirect_url(request) == reverse("panel:dashboard")
    request.user = supplier
    assert AccountAdapter().get_login_redirect_url(request) != reverse("panel:dashboard")


def test_site_header_links_staff_to_panel(client, manager):
    client.force_login(manager)
    html = client.get(reverse("listings:catalog")).content.decode()
    assert reverse("panel:dashboard") in html


# --- Цена дилера ---------------------------------------------------------------------------------


def test_dealer_price_only_for_manager_and_superuser(manager, moderator, superuser, supplier):
    listing = ListingFactory()
    assert can_view_dealer_price(manager, listing) and can_view_dealer_price(superuser, listing)
    assert not can_view_dealer_price(moderator, listing)
    assert not can_view_dealer_price(supplier, listing)
    assert can_view_dealer_price(listing.dealer.user, listing)


# --- Дашборд -------------------------------------------------------------------------------------


def test_dashboard_cards_by_role(client, manager, moderator):
    _order()
    supplier = SupplierFactory()
    profile = supplier.supplier_profile
    profile.verification_status = VerificationStatus.PENDING
    profile.save()

    client.force_login(manager)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert "Новые заказы" in html and "Непрочитанные чаты" in html
    assert "Ждут проверки документов" not in html

    client.force_login(moderator)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert "Ждут проверки документов" in html and "Новые заказы" not in html


def test_revenue_only_for_superuser(client, manager, superuser):
    _order()
    client.force_login(manager)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert "Наш доход" not in html and "Принято наличными" in html
    client.force_login(superuser)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert "Наш доход" in html and "Наш доход по дням" in html


def test_period_stats_numbers(superuser):
    _order(quantity="10", price="100")  # наценка 10% по умолчанию → наш доход 100
    _order(status=OrderStatus.CANCELLED)  # отменённый в доход не входит
    order = _order(quantity="1", price="50")
    order_services.add_payment(order, "prepayment", Decimal("20"), StaffFactory())

    stats = panel_services.period_stats(superuser, "today")
    assert stats.orders_total == 3
    assert dict((s.value, n) for s, _label, n in stats.orders_by_status)[OrderStatus.CANCELLED] == 1
    assert stats.revenue == Decimal("105.00")
    assert stats.cash_in == Decimal("20.00")


def test_period_filter_remembered(client, superuser):
    client.force_login(superuser)
    client.get(reverse("panel:dashboard"), {"period": "month"})
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert 'href="?period=month"' in html and 'aria-current="true">30 дней' in html


def test_chart_svg_and_table(client, superuser):
    _order()
    client.force_login(superuser)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert html.count('role="img"') == 2  # заказы и доход — два отдельных графика
    assert "<path d=" in html and "Показать таблицей" in html
    assert "<title>" in html  # подсказка при наведении на столбец
    series = panel_services.daily_series(superuser)
    assert len(series) == 30 and series[-1].orders == 1


def test_daily_series_counts_by_local_day(superuser):
    order = _order()
    Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=3))
    series = panel_services.daily_series(superuser)
    assert series[-4].orders == 1 and series[-1].orders == 0


# --- Поиск ---------------------------------------------------------------------------------------


def test_search_by_order_number_phone_and_inn(client, manager, moderator):
    order = _order()
    user = SupplierFactory(phone="+992 90 123-45-67", first_name="Фарход")
    dealer = ListingFactory().dealer
    dealer.inn = "123456789"
    dealer.save()

    client.force_login(manager)
    html = client.get(reverse("panel:search"), {"q": order.number}).content.decode()
    assert order.title in html
    html = client.get(reverse("panel:search"), {"q": "90 123 45"}).content.decode()
    assert user.email in html
    html = client.get(reverse("panel:search"), {"q": "123456789"}).content.decode()
    assert dealer.user.email in html

    # модератор не видит заказы в поиске, но видит пользователей
    client.force_login(moderator)
    html = client.get(reverse("panel:search"), {"q": str(order.pk)}).content.decode()
    assert order.title not in html
    assert user.email in client.get(reverse("panel:search"), {"q": "Фарход"}).content.decode()


def test_search_empty_state(client, manager):
    client.force_login(manager)
    html = client.get(reverse("panel:search"), {"q": "zzzzqqq"}).content.decode()
    assert "Ничего не найдено" in html


# --- Счётчики --------------------------------------------------------------------------------------


def test_counters_json_by_role(client, manager, moderator):
    _order()
    client.force_login(manager)
    data = client.get(reverse("panel:counters")).json()
    assert set(data) == {"orders", "offers", "assess", "claims", "chats", "stale"} and data["orders"] == 1
    client.force_login(moderator)
    assert set(client.get(reverse("panel:counters")).json()) == {"verification", "stale", "disputes", "flagged"}


def test_menu_badges_rendered(client, manager):
    _order()
    client.force_login(manager)
    html = client.get(reverse("panel:dashboard")).content.decode()
    assert 'data-counter="orders"' in html and 'data-counter-value="orders"' in html


@pytest.mark.django_db(transaction=True)
def test_staff_ws_gets_counters_event_on_new_order(manager, supplier):
    app = URLRouter(websocket_urlpatterns)

    async def run():
        staff_ws = WebsocketCommunicator(app, "/ws/notifications/")
        staff_ws.scope["user"] = manager
        assert (await staff_ws.connect())[0]
        client_ws = WebsocketCommunicator(app, "/ws/notifications/")
        client_ws.scope["user"] = supplier
        assert (await client_ws.connect())[0]

        await database_sync_to_async(_order)()
        # сотрудник получает «пересчитай счётчики» (без данных); по пути могут прийти уведомления
        for _ in range(10):
            event = await staff_ws.receive_json_from(timeout=5)
            if event.get("type") == "counters":
                assert event == {"type": "counters"}
                break
        else:
            pytest.fail("Событие counters не пришло")
        # клиент (не участник заказа) ничего не получает
        assert await client_ws.receive_nothing(timeout=0.5)
        await staff_ws.disconnect()
        await client_ws.disconnect()

    async_to_sync(run)()


# --- Общие требования к страницам панели -----------------------------------------------------------


def test_panel_pages_have_confirm_dialog_csp_and_noindex(client, superuser):
    client.force_login(superuser)
    response = client.get(reverse("panel:dashboard"))
    html = response.content.decode()
    assert 'id="confirm-dialog"' in html and "js/panel.js" in html
    assert 'name="robots" content="noindex, nofollow"' in html
    assert "unsafe-inline" not in response["Content-Security-Policy"]
    assert "onclick=" not in html and "onsubmit=" not in html


# --- Таблицы: сортировка, фильтры в сессии ----------------------------------------------------------


def test_list_state_sort_whitelist_and_saved_filters(manager):
    from django.contrib.sessions.backends.db import SessionStore

    from apps.panel.tables import ListState

    session = SessionStore()

    def request(**params):
        req = RequestFactory().get("/panel/orders/", params)
        req.session = session
        req.user = manager
        return req

    sorts = {"date": "created_at", "total": "quantity"}
    state = ListState(request(status="new", sort="total"), "orders", sorts=sorts, default_sort="-date",
                      filters=("status", "q"))
    assert state.sort == "total" and state.get("status") == "new"
    assert state.sort_link("total") == "?status=new&sort=-total"  # повторный клик — обратный порядок
    assert state.sort_link("date") == "?status=new&sort=-date"

    # без параметров — фильтры и сортировка из сессии
    state = ListState(request(), "orders", sorts=sorts, default_sort="-date", filters=("status", "q"))
    assert state.sort == "total" and state.get("status") == "new"

    # недопустимая сортировка (попытка подставить поле) → по умолчанию
    state = ListState(request(sort="password"), "orders", sorts=sorts, default_sort="-date", filters=("status",))
    assert state.sort == "-date"

    # «сбросить» очищает сохранённое
    state = ListState(request(reset="1"), "orders", sorts=sorts, default_sort="-date", filters=("status",))
    assert state.get("status") == "" and state.sort == "-date"
