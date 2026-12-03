"""
Полнотекстовый поиск PostgreSQL (конфигурация `russian`).

В каждой карточке хранится `search_vector` (GIN-индекс) из названия товара (вес A),
марки (B), категории (C) и описания (D). Пересчитывается при сохранении карточки и при
переименовании позиции справочника (signals.py).

Запрос пользователя превращается в префиксный tsquery: «цем м40» → `цем:* & м40:*`,
поэтому ищется и по началу слова, что удобно при наборе с телефона.
"""

import re

from django.contrib.postgres.search import SearchQuery, SearchVector
from django.db.models import Value

MAX_TERMS = 8
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def build_search_query(text: str):
    """Безопасный префиксный tsquery из произвольной строки или None, если искать нечего."""
    tokens = [t for t in _TOKEN_RE.findall((text or "").lower()) if t.strip("_")][:MAX_TERMS]
    if not tokens:
        return None
    raw = " & ".join(f"{t}:*" for t in tokens)
    return SearchQuery(raw, search_type="raw", config="russian")


def _vector(text, weight):
    return SearchVector(Value(text or ""), weight=weight, config="russian")


def update_search_vector(listing):
    """Пересчитать search_vector одной карточки (без повторного save())."""
    from .models import Listing

    product = listing.product
    vector = (
        _vector(product.name, "A")
        + _vector(listing.grade.name if listing.grade_id else "", "B")
        + _vector(product.category.name, "C")
        + _vector(listing.description, "D")
    )
    Listing.objects.filter(pk=listing.pk).update(search_vector=vector)


def update_search_vectors(queryset):
    for listing in queryset.select_related("product__category", "grade"):
        update_search_vector(listing)
