"""
IP-адрес клиента — один способ на весь проект (журнал, django-axes, django-ratelimit, доступ по IP).

За обратным прокси (nginx) настоящий адрес — в X-Forwarded-For. Доверяем этому заголовку ровно
настолько, насколько настроено: `TRUSTED_PROXY_COUNT` — сколько наших прокси стоит перед Django.
0 (по умолчанию) — заголовок игнорируется, берётся REMOTE_ADDR (подделать его клиент не может).
"""

import ipaddress

from django.conf import settings


def get_client_ip(request) -> str:
    remote = request.META.get("REMOTE_ADDR", "") or ""
    proxies = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    if proxies > 0:
        forwarded = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        # каждый наш прокси дописывает адрес справа: клиент — proxies-й адрес с конца
        if len(forwarded) >= proxies:
            candidate = forwarded[-proxies]
            if _is_ip(candidate):
                return candidate
    return remote


def axes_username(request, credentials=None) -> str:
    """Логин для django-axes: allauth передаёт email, форма входа — поле «login». В нижнем регистре."""
    value = ""
    if credentials:
        value = credentials.get("email") or credentials.get("username") or credentials.get("login") or ""
    if not value and request is not None:
        data = getattr(request, "POST", {}) or {}
        value = data.get("login") or data.get("email") or data.get("username") or ""
    return str(value).strip().lower()


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def ip_in_list(ip: str, allowed) -> bool:
    """Входит ли адрес в список адресов/подсетей (например ["10.0.0.0/8", "93.170.1.2"])."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for item in allowed:
        try:
            if address in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False
