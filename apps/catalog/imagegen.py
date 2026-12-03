"""
Изображения-примеры для позиций справочника.

Провайдеры (IMAGE_PROVIDER в .env):
    openverse  — НАСТОЯЩИЕ фото со свободными лицензиями (CC BY, CC BY-SA, CC0, public domain)
                 через Openverse API. Бесплатно, без ключа. По умолчанию.
                 Автор, лицензия и ссылка сохраняются и показываются у фото (так требует CC BY).
    openai     — генерация ИИ (OpenAI Images API), платно, нужен IMAGE_API_KEY.
    (пусто)    — только SVG-заглушки.

Прочие настройки: IMAGE_MODEL, IMAGE_SIZE, IMAGE_QUALITY (для openai),
IMAGE_MONTHLY_LIMIT — максимум ПЛАТНЫХ запросов в месяц (0 — без лимита).

Как добавить провайдера (Stability, Replicate, Pexels …): наследник `ImageProvider`
с `generate(prompt) -> bytes` (ИИ) или `fetch(product, grade, prompt) -> ImageResult` (поиск фото),
запись в PROVIDERS и IMAGE_PROVIDER=<имя>. Промпт, WebP, заглушки, журнал и лимит — в `ImageGenerator`.
"""

import base64
import io
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from PIL import Image

from .images import placeholder_svg
from .models import DEFAULT_PROMPT_TEMPLATE, CatalogImage, Grade, ImageGenerationLog, ImageSource, Product

logger = logging.getLogger(__name__)

WEBP_MAX_SIDE = 1024
WEBP_QUALITY = 80
HTTP_TIMEOUT = 120
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
# Без личных данных: только название клиента (Wikimedia и Openverse просят осмысленный User-Agent)
USER_AGENT = "OYANDASOZ-catalog/1.0 (construction materials catalog; example product photos)"


class ImageGenerationError(Exception):
    """Провайдер вернул ошибку — задачу можно повторить."""


class ImageRateLimitError(ImageGenerationError):
    """Провайдер ответил «слишком много запросов» / закончилась квота."""


class ImageLimitReached(Exception):
    """Достигнут наш месячный лимит IMAGE_MONTHLY_LIMIT — повторять бессмысленно."""


class ImageNotFound(ImageGenerationError):
    """Поиск ничего подходящего не нашёл — повторять бессмысленно (поправьте запрос в админке)."""


@dataclass
class ImageResult:
    content: bytes
    source: str = ImageSource.AI
    author: str = ""
    license: str = ""
    source_url: str = ""


# --- Промпт ---------------------------------------------------------------------------------


class _SafeDict(dict):
    def __missing__(self, key):  # неизвестная подстановка в шаблоне админа не роняет генерацию
        return ""


def build_prompt(product: Product, grade: Grade | None = None) -> str:
    """Промпт из данных позиции и шаблона категории (или общего шаблона)."""
    category = product.category
    tpl = getattr(category, "prompt_template", None)
    template = tpl.template if tpl and tpl.template.strip() else DEFAULT_PROMPT_TEMPLATE
    packaging = tpl.packaging if tpl else f"typical retail packaging, sold by {product.unit.name}"
    values = _SafeDict(
        product=product.name,
        grade=grade.name if grade else "",
        packaging=packaging,
        unit=product.unit.name,
        category=category.name,
    )
    text = template.format_map(values)
    # убираем двойные пробелы и «пустые» запятые, если марки нет
    return " ".join(text.split()).replace(" ,", ",")


def search_query(product: Product) -> str:
    """Английский запрос для поиска фото: поле товара, иначе — название категории."""
    return product.image_query.strip() or product.category.name


# --- HTTP -------------------------------------------------------------------------------------


def _http_get(url: str, *, accept_json=False) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = resp.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise ImageRateLimitError(f"429 Too Many Requests: {url}") from exc
        raise ImageGenerationError(f"HTTP {exc.code}: {url}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ImageGenerationError(f"Сеть недоступна: {exc}") from exc
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ImageGenerationError(f"Файл слишком большой: {url}")
    return data


# --- Провайдеры -------------------------------------------------------------------------------


class ImageProvider:
    name = "base"
    requires_key = True   # без IMAGE_API_KEY провайдер не используется
    is_paid = True        # учитывается в IMAGE_MONTHLY_LIMIT

    def __init__(self, api_key: str = ""):
        self.api_key = api_key

    def generate(self, prompt: str) -> bytes:
        raise NotImplementedError

    def fetch(self, product, grade, prompt: str) -> ImageResult:
        """По умолчанию — ИИ-генерация по промпту."""
        return ImageResult(content=self.generate(prompt), source=ImageSource.AI)


class OpenAIImageProvider(ImageProvider):
    """OpenAI Images API: POST /v1/images/generations, ответ — base64 (или ссылка)."""

    name = "openai"
    url = "https://api.openai.com/v1/images/generations"

    def _request(self, payload: dict) -> dict:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:500]
            if exc.code == 429:
                raise ImageRateLimitError(f"OpenAI 429: {body}") from exc
            raise ImageGenerationError(f"OpenAI {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ImageGenerationError(f"OpenAI недоступен: {exc}") from exc

    def generate(self, prompt: str) -> bytes:
        payload = {
            "model": settings.IMAGE_MODEL or "gpt-image-1",
            "prompt": prompt,
            "size": settings.IMAGE_SIZE,
            "quality": settings.IMAGE_QUALITY,
            "n": 1,
        }
        data = self._request(payload)
        try:
            item = data["data"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise ImageGenerationError(f"Неожиданный ответ OpenAI: {str(data)[:300]}") from exc
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            return _http_get(item["url"])
        raise ImageGenerationError("В ответе OpenAI нет картинки")


class OpenverseImageProvider(ImageProvider):
    """
    Настоящие фото из Openverse (WordPress): Wikimedia Commons, Flickr и др.
    Только лицензии, разрешающие коммерческое использование и изменение (by, by-sa, cc0, pdm),
    только фотографии.

    1. Если у товара заполнено `photo_ids` (подобраны вручную) — берём их, марки — по очереди.
    2. Иначе поиск по `image_query` (варианты через «|»), а из выдачи — только релевантное:
       слово запроса есть в названии или тегах фото, и нет слов-исключений (оружие и т.п.).
    """

    name = "openverse"
    requires_key = False
    is_paid = False
    api = "https://api.openverse.org/v1/images/"
    licenses = "by,by-sa,cc0,pdm"
    # «mortar» — это и раствор, и миномёт; такие фото в каталоге стройматериалов не нужны
    stop_words = {"weapon", "military", "army", "artillery", "soviet", "howitzer", "gun", "war", "missile"}

    def search(self, query: str) -> list[dict]:
        params = urllib.parse.urlencode({
            "q": query,
            "license": self.licenses,
            "category": "photograph",
            "mature": "false",
            "page_size": 20,
        })
        try:
            data = json.loads(_http_get(f"{self.api}?{params}"))
        except json.JSONDecodeError as exc:
            raise ImageGenerationError(f"Openverse вернул не JSON: {exc}") from exc
        return data.get("results") or []

    def get(self, image_id: str) -> dict:
        try:
            return json.loads(_http_get(f"{self.api}{urllib.parse.quote(image_id)}/"))
        except json.JSONDecodeError as exc:
            raise ImageGenerationError(f"Openverse вернул не JSON: {exc}") from exc

    @classmethod
    def is_relevant(cls, item: dict, query: str) -> bool:
        words = {w for w in re.findall(r"\w+", query.lower()) if len(w) >= 3}
        tags = " ".join((t.get("name") or "").lower() for t in item.get("tags") or [])
        text = f"{(item.get('title') or '').lower()} {tags}"
        found = set(re.findall(r"\w+", text))
        return any(w in text for w in words) and not (found & cls.stop_words)

    def candidates(self, product) -> list[dict]:
        """Релевантные результаты по первому варианту запроса, где их хотя бы 2."""
        last = []
        for query in [q.strip() for q in search_query(product).split("|") if q.strip()]:
            good = [r for r in self.search(query) if self.is_relevant(r, query)]
            if len(good) >= 2:
                return good
            last = good or last
        return last

    def fetch(self, product, grade, prompt: str) -> ImageResult:
        ids = [x for x in re.split(r"[,\s]+", product.photo_ids or "") if x]
        if ids:
            items = [self.get(image_id) for image_id in ids]
        else:
            items = self.candidates(product)
        if not items:
            raise ImageNotFound(f"Openverse: ничего подходящего по запросу «{search_query(product)}»")
        # марки одного товара — разные фото: сдвиг по порядковому номеру марки
        offset = 0
        if grade is not None:
            grade_ids = list(product.grades.filter(is_active=True).values_list("pk", flat=True))
            offset = grade_ids.index(grade.pk) if grade.pk in grade_ids else 0
        k = offset % len(items)
        ordered = items[k:] + items[:k]
        last_error = None
        for item in ordered[:5]:
            for url in (item.get("url"), item.get("thumbnail")):
                if not url:
                    continue
                try:
                    content = _http_get(url)
                    to_webp(content)  # проверяем, что это действительно картинка
                except ImageGenerationError as exc:
                    last_error = exc
                    continue
                return self._result(item, content, url)
        raise last_error or ImageGenerationError(f"Openverse: не удалось скачать фото для «{product}»")

    @staticmethod
    def _result(item, content, url) -> ImageResult:
        license_name = item.get("license", "")
        license_label = (
            "Public Domain" if license_name == "pdm"
            else f"CC {license_name.upper()} {item.get('license_version', '')}".strip()
        )
        return ImageResult(
            content=content,
            source=ImageSource.STOCK,
            author=(item.get("creator") or "")[:200],
            license=license_label[:50],
            source_url=(item.get("foreign_landing_url") or url)[:500],
        )


# Имя → класс. Сюда добавляются StabilityImageProvider, ReplicateImageProvider и т.д.
PROVIDERS: dict[str, type[ImageProvider]] = {
    "openverse": OpenverseImageProvider,
    "openai": OpenAIImageProvider,
}


# --- Генератор --------------------------------------------------------------------------------


def to_webp(raw: bytes) -> bytes:
    """Сжатие в WebP: не больше 1024 px по большей стороне, качество 80."""
    try:
        with Image.open(io.BytesIO(raw)) as src:
            img = src.convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ImageGenerationError(f"Получена не картинка: {exc}") from exc
    img.thumbnail((WEBP_MAX_SIDE, WEBP_MAX_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=WEBP_QUALITY, method=6)
    return buf.getvalue()


def month_usage(paid_only=True) -> int:
    """Запросов к платным API в текущем месяце (успешных и нет — деньги могли списаться)."""
    start = timezone.localdate().replace(day=1)
    qs = ImageGenerationLog.objects.filter(created_at__date__gte=start)
    if paid_only:
        # неизвестный провайдер считаем платным — лимит не обойти случайно
        free = [name for name, cls in PROVIDERS.items() if not cls.is_paid]
        qs = qs.exclude(provider__in=free)
    return qs.count()


def iter_positions(missing_only=True, real_only=False):
    """
    Позиции справочника: каждая активная марка, а у товаров без марок — сам товар.
    missing_only: только без картинки (если real_only — заглушка не считается картинкой).
    """
    products = Product.objects.filter(is_active=True, category__is_active=True).select_related(
        "category", "unit"
    ).prefetch_related("grades", "catalog_images")
    for product in products:
        grades = [g for g in product.grades.all() if g.is_active]
        for grade in grades or [None]:
            if missing_only:
                existing = [
                    i for i in product.catalog_images.all() if i.grade_id == (grade.pk if grade else None)
                ]
                if existing and (not real_only or any(not i.is_placeholder for i in existing)):
                    continue
            yield product, grade


class ImageGenerator:
    """Подбирает/генерирует и сохраняет картинку позиции (или заглушку, если провайдер не настроен)."""

    def __init__(self, provider: ImageProvider | None = None):
        if provider is None:
            provider_cls = PROVIDERS.get(settings.IMAGE_PROVIDER)
            key = settings.IMAGE_API_KEY
            if settings.IMAGE_PROVIDER and provider_cls is None:
                logger.error("Неизвестный IMAGE_PROVIDER=%r — используем заглушки", settings.IMAGE_PROVIDER)
            if provider_cls and (key or not provider_cls.requires_key):
                provider = provider_cls(key)
        self.provider = provider

    @property
    def is_configured(self) -> bool:
        return self.provider is not None

    def _existing(self, product, grade):
        return CatalogImage.objects.filter(product=product, grade=grade).first()

    @transaction.atomic
    def _save(self, product, grade, content: bytes, filename: str, *, result: ImageResult | None, prompt: str):
        image = self._existing(product, grade) or CatalogImage(product=product, grade=grade)
        old_name = image.image.name if image.pk else None
        image.image.save(filename, ContentFile(content), save=False)
        source = result.source if result else ImageSource.PLACEHOLDER
        image.source = source
        image.is_ai_generated = source == ImageSource.AI
        image.provider = self.provider.name if (result and self.provider) else "placeholder"
        image.prompt = prompt
        image.author = result.author if result else ""
        image.license = result.license if result else ""
        image.source_url = result.source_url if result else ""
        image.created_at = timezone.now()
        image.save()
        if old_name and old_name != image.image.name:
            image.image.storage.delete(old_name)
        return image

    def save_placeholder(self, product, grade=None, *, keep_existing=True) -> CatalogImage:
        """SVG-заглушка. keep_existing — не затирать уже имеющуюся картинку."""
        existing = self._existing(product, grade)
        if existing and keep_existing:
            return existing
        svg = placeholder_svg(product, grade).encode()
        return self._save(product, grade, svg, "placeholder.svg", result=None, prompt="")

    def generate(self, product, grade=None, *, force=False) -> CatalogImage | None:
        """
        Картинка для позиции. Без провайдера — заглушка. Ошибка → заглушка + ImageGenerationError
        (задача Celery повторит). Месячный лимит платного API → заглушка + ImageLimitReached.
        """
        existing = self._existing(product, grade)
        if not self.is_configured:
            # без провайдера --force перерисовывает заглушку (например, после смены иконки категории)
            return self.save_placeholder(product, grade, keep_existing=not force)
        if existing and not existing.is_placeholder and not force:
            return existing

        limit = settings.IMAGE_MONTHLY_LIMIT
        if self.provider.is_paid and limit and month_usage() >= limit:
            self.save_placeholder(product, grade)
            raise ImageLimitReached(f"Достигнут месячный лимит платных генераций ({limit})")

        # провайдер-поиск (свой fetch) получает запрос, ИИ-провайдер — промпт
        is_search = type(self.provider).fetch is not ImageProvider.fetch
        prompt = f"search: {search_query(product)}" if is_search else build_prompt(product, grade)
        try:
            result = self.provider.fetch(product, grade, build_prompt(product, grade))
            webp = to_webp(result.content)
        except ImageGenerationError as exc:
            ImageGenerationLog.objects.create(
                product=product, grade=grade, provider=self.provider.name, success=False, error=str(exc)[:2000]
            )
            logger.warning("Картинка для %s / %s не получена: %s", product, grade, exc)
            self.save_placeholder(product, grade)
            raise
        ImageGenerationLog.objects.create(product=product, grade=grade, provider=self.provider.name, success=True)
        return self._save(product, grade, webp, "image.webp", result=result, prompt=prompt)
