"""
HTML-оформление писем с логотипом.

Логотип (static/img/logo/email/oyandasoz-logo-main-white.png) вкладывается в письмо как inline-картинка
с Content-ID — так он виден, даже если сайт недоступен снаружи (localhost) и внешние картинки
в почтовике заблокированы.
"""

from email.mime.image import MIMEImage
from functools import lru_cache

from django.conf import settings
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string

LOGO_CID = "oyandasoz-logo"
LOGO_STATIC_PATH = "img/logo/email/oyandasoz-logo-main-white.png"


def render_html(subject: str, text: str, url: str = "", code: str = "") -> str:
    """
    HTML-версия письма: логотип, заголовок, текст (ссылки кликабельны), кнопка «Открыть на сайте»;
    `code` — код подтверждения крупным блоком (письмо с кодом при регистрации).
    """
    return render_to_string(
        "emails/base.html",
        {
            "subject": str(subject),
            "text": str(text),
            "url": url,
            "code": code,
            "logo_cid": LOGO_CID,
            "site_name": settings.SITE_NAME,
        },
    )


@lru_cache(maxsize=1)
def _logo_bytes() -> bytes | None:
    path = finders.find(LOGO_STATIC_PATH)
    if not path:
        return None
    with open(path, "rb") as fh:
        return fh.read()


def attach_logo(message) -> None:
    """Вкладывает логотип, если HTML-версия на него ссылается (письмо становится multipart/related)."""
    html = next((content for content, mimetype in message.alternatives if mimetype == "text/html"), "")
    if f"cid:{LOGO_CID}" not in html:
        return
    data = _logo_bytes()
    if data is None:
        return
    image = MIMEImage(data, "png")
    image.add_header("Content-ID", f"<{LOGO_CID}>")
    image.add_header("Content-Disposition", "inline", filename="oyandasoz-logo.png")
    message.mixed_subtype = "related"
    message.attach(image)
