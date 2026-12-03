"""Премиальный «золотой» стиль: шрифты, CSP, без эмодзи в интерфейсе, бейджи уровней."""

import re

import pytest
from django.template import Context, Template
from django.urls import reverse

from tests.factories import ListingFactory

EMOJI = re.compile(r"[☀-➿⬜]|[\U0001F300-\U0001FAFF]")


def _no_emoji(html):
    found = EMOJI.findall(html)
    assert not found, f"эмодзи в интерфейсе: {found}"


@pytest.mark.django_db
def test_fonts_with_cyrillic_and_csp(client):
    response = client.get(reverse("core:home"))
    html = response.content.decode()
    assert "family=Montserrat:wght@600;700" in html and "family=Source+Sans+3:wght@400;600;700" in html
    assert "cyrillic-ext" in html and "display=swap" in html
    assert 'rel="preconnect" href="https://fonts.gstatic.com"' in html
    csp = response["Content-Security-Policy"]
    assert "https://fonts.googleapis.com" in csp and "https://fonts.gstatic.com" in csp


@pytest.mark.django_db
def test_site_pages_without_emoji(client, supplier):
    listing = ListingFactory()
    listing.dealer.is_trusted = True
    listing.dealer.save()
    _no_emoji(client.get(reverse("core:home")).content.decode())
    client.force_login(supplier)
    _no_emoji(client.get(reverse("listings:catalog")).content.decode())
    _no_emoji(client.get(reverse("listings:detail", args=[listing.pk])).content.decode())


def test_panel_without_emoji(client, superuser):
    client.force_login(superuser)
    html = client.get(reverse("panel:dashboard")).content.decode()
    _no_emoji(html)
    assert 'class="nav-item"' in html and 'aria-current="page"' in html


def test_level_badges_have_icon_and_text():
    html = Template('{% level_badge "newcomer" %}{% level_badge "experienced" %}{% level_badge "expert" %}'
                    "{% trusted_badge %}").render(Context())
    for css, text in (("level-novice", "Новичок"), ("level-experienced", "Опытный"), ("level-expert", "Эксперт")):
        assert css in html and text in html
    assert html.count("<svg") == 4  # различаются не только цветом: иконка + текст
    assert "Проверенный дилер" in html


def test_icons_are_outline_and_hidden_from_screen_readers():
    html = Template('{% ui_icon "check" %}{% ui_icon "lock" "size-4" "Только просмотр" %}').render(Context())
    assert html.count('stroke-width="1.5"') == 2 and 'fill="none"' in html
    assert 'aria-hidden="true"' in html and 'aria-label="Только просмотр"' in html
