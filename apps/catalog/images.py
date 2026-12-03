"""
Какую картинку показать у товара и SVG-заглушка.

Приоритет (choose_image):
1. фото дилера (его реальный товар) — без пометки;
2. фото-пример позиции (свободная лицензия) или ИИ-картинка: сначала точной марки, потом товара —
   с пометкой «Фото для примера» и подписью автора;
3. SVG-заглушка (сохранённая или нарисованная на лету) — иконка категории и название.
"""

from dataclasses import dataclass
from xml.sax.saxutils import escape

from django.urls import reverse


@dataclass(frozen=True)
class DisplayImage:
    url: str
    full_url: str
    is_example: bool = False       # фото со свободной лицензией или ИИ → пометка «Фото для примера»
    is_placeholder: bool = False   # SVG-заглушка
    is_dealer_photo: bool = False
    credit: str = ""               # автор и лицензия (для CC BY — обязательно)
    credit_url: str = ""


def catalog_image_for(product, grade_id=None):
    """
    Лучшая картинка позиции из справочника: фото/ИИ точной марки → фото/ИИ товара → заглушка марки → заглушка товара.
    Использует product.catalog_images.all() — в списках подгружайте через prefetch_related.
    """
    images = list(product.catalog_images.all())
    exact = [i for i in images if grade_id and i.grade_id == grade_id]
    general = [i for i in images if i.grade_id is None]
    for group in (exact, general):
        for image in group:
            if not image.is_placeholder:
                return image
    for group in (exact, general):
        if group:
            return group[0]
    return None


def placeholder_url(product, grade_id=None) -> str:
    url = reverse("catalog:placeholder", args=[product.pk])
    return f"{url}?grade={grade_id}" if grade_id else url


def choose_image(listing) -> DisplayImage:
    """Картинка для карточки товара дилера: дилерское > сгенерированное > заглушка."""
    photo = listing.main_photo
    if photo is not None:
        return DisplayImage(url=photo.thumb_url, full_url=photo.image.url, is_dealer_photo=True)
    image = catalog_image_for(listing.product, listing.grade_id)
    if image is not None:
        return DisplayImage(
            url=image.image.url,
            full_url=image.image.url,
            is_example=not image.is_placeholder,
            is_placeholder=image.is_placeholder,
            credit=image.credit,
            credit_url=image.source_url,
        )
    url = placeholder_url(listing.product, listing.grade_id)
    return DisplayImage(url=url, full_url=url, is_placeholder=True)


def _wrap(text: str, width: int = 22, max_lines: int = 3) -> list[str]:
    """Перенос названия по словам для SVG (у <text> нет автопереноса)."""
    lines, current = [], ""
    for word in text.split():
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: width - 1] + "…"
    return lines


def placeholder_svg(product, grade=None) -> str:
    """Простая SVG-заглушка 800×600 в стиле сайта: линейная иконка (без эмодзи), название товара и марка."""
    title_lines = _wrap(product.name)
    y0 = 380
    tspans = "".join(
        f'<tspan x="400" y="{y0 + i * 46}">{escape(line)}</tspan>' for i, line in enumerate(title_lines)
    )
    grade_text = ""
    if grade is not None:
        grade_y = y0 + len(title_lines) * 46 + 14
        grade_text = (
            f'<text x="400" y="{grade_y}" text-anchor="middle" font-size="34" fill="#7A5E26" '
            f'font-family="Segoe UI, Arial, sans-serif" font-weight="600">{escape(grade.name)}</text>'
        )
    # Иконка «куб» Heroicons (outline), масштаб ×5.5: 24 px → 132 px, по центру сверху
    cube = "m21 7.5-9-5.25L3 7.5m18 0-9 5.25m9-5.25v9l-9 5.25M3 7.5l9 5.25M3 7.5v9l9 5.25m0-9v9"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600" width="800" height="600">'
        '<rect width="800" height="600" fill="#FBF7EE"/>'
        '<rect x="16" y="16" width="768" height="568" rx="28" fill="none" stroke="#E7E5E0" stroke-width="4"/>'
        f'<g transform="translate(334 120) scale(5.5)" fill="none" stroke="#9C7A35" stroke-width="1.5" '
        f'stroke-linecap="round" stroke-linejoin="round"><path d="{cube}"/></g>'
        f'<text text-anchor="middle" font-size="38" fill="#1A1A1A" font-family="Segoe UI, Arial, sans-serif" '
        f'font-weight="600">{tspans}</text>'
        f"{grade_text}</svg>"
    )
