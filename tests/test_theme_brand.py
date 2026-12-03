"""Тёмная тема (сохранение выбора, без «вспышки») и логотипы бренда (шапка, админка, письма, иконки)."""

import json

import pytest
from django.contrib.staticfiles import finders
from django.core import mail
from django.urls import reverse

from apps.accounts.models import Theme
from apps.notifications.emails import LOGO_CID
from apps.notifications.models import NotificationKind
from apps.notifications.services import notify

pytestmark = pytest.mark.django_db


# --- Сохранение темы ---------------------------------------------------------------------------


def test_theme_saved_in_profile(client, supplier):
    assert supplier.theme == Theme.AUTO  # по умолчанию — как в системе
    client.force_login(supplier)
    response = client.post(reverse("accounts:set_theme"), {"theme": "dark"})
    assert response.status_code == 204
    supplier.refresh_from_db()
    assert supplier.theme == Theme.DARK


def test_theme_rejects_unknown_value_and_get(client, supplier):
    client.force_login(supplier)
    assert client.post(reverse("accounts:set_theme"), {"theme": "pink"}).status_code == 400
    assert client.get(reverse("accounts:set_theme")).status_code == 405
    supplier.refresh_from_db()
    assert supplier.theme == Theme.AUTO


def test_theme_endpoint_requires_login(client):
    response = client.post(reverse("accounts:set_theme"), {"theme": "dark"})
    assert response.status_code == 302 and "login" in response["Location"]


def test_server_renders_saved_theme_without_flash(client, supplier):
    supplier.theme = Theme.DARK
    supplier.save(update_fields=["theme"])
    client.force_login(supplier)
    html = client.get(reverse("core:home")).content.decode()
    assert 'data-theme-server="dark" class=" dark"' in html
    # inline-скрипт темы стоит в <head> раньше подключения CSS
    assert html.index('localStorage.getItem("theme")') < html.index("dist/app.css")
    assert 'data-theme-url="/theme/"' in html


def test_anonymous_gets_toggle_without_server_theme(client):
    html = client.get(reverse("core:home")).content.decode()
    assert "data-theme-server=\"" not in html
    assert "data-theme-toggle" in html and "data-theme-url" not in html


# --- Логотипы ----------------------------------------------------------------------------------


def test_header_logos_link_home_with_alt(client):
    html = client.get(reverse("listings:catalog")).content.decode()
    for name in ("oyandasoz-icon.png", "oyandasoz-logo-horizontal.png", "oyandasoz-logo-horizontal-dark.png"):
        assert f"img/logo/web/{name}" in html
    assert 'class="hidden h-10 w-auto lg:block lg:dark:hidden"' in html
    assert 'class="hidden h-10 w-auto lg:dark:block"' in html
    assert html.count('alt="OyandaSoz"') >= 5  # шапка (3) + подвал (2)
    assert "<footer" in html


@pytest.mark.parametrize("url_name", ["core:home", "account_login", "account_signup"])
def test_main_logo_on_hero_and_auth_pages(client, url_name):
    html = client.get(reverse(url_name)).content.decode()
    assert "oyandasoz-logo-main.png" in html
    assert "oyandasoz-logo-main-dark-transparent.png" in html
    assert 'class="logo-light' in html and 'class="logo-dark' in html


def test_404_page_has_logo(client):
    response = client.get("/no-such-page/")
    assert response.status_code == 404
    assert "oyandasoz-logo-main-dark-transparent.png" in response.content.decode()


def test_500_template_renders_without_context():
    from django.template.loader import render_to_string

    html = render_to_string("500.html")
    assert "oyandasoz-logo-main.png" in html and "500" in html


def test_empty_catalog_shows_logo(client):
    html = client.get(reverse("listings:catalog"), {"q": "несуществующийтовар"}).content.decode()
    assert "Ничего не найдено" in html and "oyandasoz-logo-main.png" in html


def test_admin_header_logos_unfold(client, superuser):
    client.force_login(superuser)
    html = client.get(reverse("admin:index")).content.decode()
    assert "img/logo/web/oyandasoz-logo-horizontal.png" in html
    assert "img/logo/web/oyandasoz-logo-horizontal-dark.png" in html


def test_icons_manifest_and_og_image(client):
    html = client.get(reverse("core:home")).content.decode()
    assert "img/icons/apple-touch-icon.png" in html and "img/icons/favicon-32.png" in html
    assert 'property="og:image" content="http://localhost:8000/static/img/icons/og-image.png"' in html
    data = json.loads(client.get(reverse("core:manifest")).content)
    assert {icon["sizes"] for icon in data["icons"]} == {"192x192", "512x512"}


@pytest.mark.parametrize(
    "path",
    [
        "img/logo/web/oyandasoz-logo-horizontal.png",
        "img/logo/web/oyandasoz-logo-main.png",
        "img/logo/email/oyandasoz-logo-main-white.png",
        "img/icons/favicon-16.png",
        "img/icons/favicon-32.png",
        "img/icons/apple-touch-icon.png",
        "img/icons/icon-192.png",
        "img/icons/icon-512.png",
        "img/icons/og-image.png",
        "js/theme.js",
    ],
)
def test_brand_static_files_exist(path):
    assert finders.find(path), path


def test_generated_icon_sizes():
    from PIL import Image

    for name, size in (("favicon-16.png", 16), ("favicon-32.png", 32), ("apple-touch-icon.png", 180),
                       ("icon-192.png", 192), ("icon-512.png", 512)):
        assert Image.open(finders.find(f"img/icons/{name}")).size == (size, size)
    assert Image.open(finders.find("img/icons/og-image.png")).size == (1200, 630)


# --- Письма ------------------------------------------------------------------------------------


def test_notification_email_has_html_with_inline_logo(supplier, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        notify(supplier, NotificationKind.ORDER, "Заказ согласован", "Внесите предоплату", url="/orders/1/", email=True)
    message = mail.outbox[0]
    html = next(content for content, mimetype in message.alternatives if mimetype == "text/html")
    assert f"cid:{LOGO_CID}" in html and "Внесите предоплату" in html
    assert "http://localhost:8000/orders/1/" in html
    raw = message.message().as_string()
    assert "multipart/related" in raw and f"Content-ID: <{LOGO_CID}>" in raw


def test_allauth_confirmation_email_has_logo(client):
    from apps.accounts.models import Role

    client.post(
        reverse("account_signup"),
        {
            "role": Role.SUPPLIER,
            "first_name": "Тест",
            "last_name": "Письмо",
            "email": "confirm@example.com",
            "contact_phone": "+992 90 123 45 67",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        },
    )
    message = mail.outbox[-1]
    assert message.to == ["confirm@example.com"]
    html = next(content for content, mimetype in message.alternatives if mimetype == "text/html")
    assert f"cid:{LOGO_CID}" in html and "letter-spacing:8px" in html  # код подтверждения — крупным блоком
    assert "[" not in html.split("<h1", 1)[1].split("</h1>", 1)[0]  # в заголовке без префикса [OYANDASOZ]


def test_heavy_logo_sources_are_not_public():
    """Исходники логотипов (в т.ч. 4096×4096, 17 МБ) — в design/logo/, а не в публичной статике."""
    from pathlib import Path

    from django.conf import settings

    for name in ("oyandasoz-logo-4096.png", "oyandasoz-logo-main-white.png", "oyandasoz-logo-dark.png"):
        assert not finders.find(f"img/logo/{name}"), name
    for static_dir in settings.STATICFILES_DIRS:
        too_big = [p.name for p in Path(static_dir).rglob("*.png") if p.stat().st_size > 1_000_000]
        assert not too_big, too_big
