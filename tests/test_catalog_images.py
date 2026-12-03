"""Картинки-примеры справочника: промпт, выбор фото, генератор с моком API, задача, команда, админка."""

import base64
import io
import json
import urllib.error
from pathlib import Path
from unittest import mock

import pytest
from celery.exceptions import Retry
from django.core.management import call_command
from django.urls import reverse
from PIL import Image

from apps.catalog import imagegen
from apps.catalog.images import catalog_image_for, choose_image
from apps.catalog.imagegen import (
    ImageGenerationError,
    ImageGenerator,
    ImageLimitReached,
    ImageProvider,
    ImageRateLimitError,
    OpenAIImageProvider,
    OpenverseImageProvider,
    build_prompt,
)
from apps.catalog.models import CatalogImage, ImageGenerationLog, PromptTemplate
from apps.catalog.tasks import generate_position_image
from apps.listings.models import ListingPhoto

from .factories import CategoryFactory, GradeFactory, ListingFactory, ProductFactory, UnitFactory, image_file

pytestmark = pytest.mark.django_db


def png_bytes(size=(1600, 1200)):
    buf = io.BytesIO()
    Image.new("RGB", size, "gray").save(buf, format="PNG")
    return buf.getvalue()


class FakeProvider(ImageProvider):
    name = "fake"

    def __init__(self, result=None, error=None):
        super().__init__("key")
        self.result, self.error, self.prompts = result, error, []

    def generate(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.result or png_bytes()


@pytest.fixture
def cement():
    category = CategoryFactory(name="Цемент и сухие смеси", icon="🪣")
    PromptTemplate.objects.create(category=category, packaging="a 50 kg paper bag")
    product = ProductFactory(
        category=category, name="Цемент", unit=UnitFactory(name="мешок 50 кг", short_name="меш."), image_query="cement bags"
    )
    return product, GradeFactory(product=product, name="М500")


# --- Промпт ------------------------------------------------------------------------------------


def test_prompt_from_position_and_category_template(cement):
    product, grade = cement
    prompt = build_prompt(product, grade)
    assert prompt.startswith("Realistic product photo of Цемент М500, a 50 kg paper bag, construction material")
    assert "no text, no logos, no brand names" in prompt


def test_prompt_without_grade_has_no_empty_gaps(cement):
    product, _grade = cement
    prompt = build_prompt(product)
    assert "Цемент, a 50 kg paper bag" in prompt
    assert "  " not in prompt and " ," not in prompt


def test_custom_template_and_unknown_placeholder(cement):
    product, grade = cement
    tpl = product.category.prompt_template
    tpl.template = "Photo: {product} / {grade} / {unit} / {category} / {oops}"
    tpl.save()
    product.category.refresh_from_db()
    assert build_prompt(product, grade) == "Photo: Цемент / М500 / мешок 50 кг / Цемент и сухие смеси /"


def test_default_template_when_category_has_none():
    product = ProductFactory(name="Гвозди", unit=UnitFactory(name="кг", short_name="кг"))
    prompt = build_prompt(product)
    assert "Гвозди, typical retail packaging, sold by кг" in prompt


# --- Генератор (мок API) ----------------------------------------------------------------------


def test_generator_saves_webp_and_logs(cement):
    product, grade = cement
    provider = FakeProvider()
    image = ImageGenerator(provider).generate(product, grade)
    assert image.is_ai_generated and image.provider == "fake"
    assert image.prompt == provider.prompts[0]
    assert image.image.name.endswith(".webp")
    with Image.open(image.image.path) as img:
        assert img.format == "WEBP" and max(img.size) == 1024
    assert ImageGenerationLog.objects.filter(success=True).count() == 1

    # повторно без --force — API не вызывается
    ImageGenerator(provider).generate(product, grade)
    assert len(provider.prompts) == 1
    ImageGenerator(provider).generate(product, grade, force=True)
    assert len(provider.prompts) == 2
    assert CatalogImage.objects.count() == 1  # картинка заменена, а не задвоена


def test_without_key_saves_svg_placeholder(cement, settings):
    settings.IMAGE_API_KEY = ""
    product, grade = cement
    image = ImageGenerator().generate(product, grade)
    assert not image.is_ai_generated and image.image.name.endswith(".svg")
    svg = image.image.read().decode()
    # без эмодзи: линейная иконка в стиле сайта + название и марка
    assert "🪣" not in svg and "stroke=\"#9C7A35\"" in svg and "Цемент" in svg and "М500" in svg
    assert not ImageGenerationLog.objects.exists()  # платных запросов не было


def test_api_error_puts_placeholder_and_raises(cement):
    product, grade = cement
    with pytest.raises(ImageGenerationError):
        ImageGenerator(FakeProvider(error=ImageRateLimitError("429"))).generate(product, grade)
    image = CatalogImage.objects.get()
    assert not image.is_ai_generated
    log = ImageGenerationLog.objects.get()
    assert not log.success and "429" in log.error


def test_api_error_keeps_existing_ai_image(cement):
    product, grade = cement
    ImageGenerator(FakeProvider()).generate(product, grade)
    with pytest.raises(ImageGenerationError):
        ImageGenerator(FakeProvider(error=ImageGenerationError("boom"))).generate(product, grade, force=True)
    assert CatalogImage.objects.get().is_ai_generated


def test_garbage_from_api_is_an_error(cement):
    product, grade = cement
    with pytest.raises(ImageGenerationError):
        ImageGenerator(FakeProvider(result=b"not an image")).generate(product, grade)


def test_monthly_limit(cement, settings):
    settings.IMAGE_MONTHLY_LIMIT = 1
    product, grade = cement
    provider = FakeProvider()
    ImageGenerator(provider).generate(product, grade)
    other = GradeFactory(product=product, name="М400")
    with pytest.raises(ImageLimitReached):
        ImageGenerator(provider).generate(product, other)
    assert len(provider.prompts) == 1
    assert CatalogImage.objects.get(grade=other).is_placeholder


def test_provider_chosen_from_settings(settings):
    settings.IMAGE_API_KEY = "sk-test"
    settings.IMAGE_PROVIDER = "openai"
    assert isinstance(ImageGenerator().provider, OpenAIImageProvider)
    settings.IMAGE_PROVIDER = "unknown"
    assert not ImageGenerator().is_configured
    settings.IMAGE_API_KEY = ""
    settings.IMAGE_PROVIDER = "openai"
    assert not ImageGenerator().is_configured      # платному нужен ключ
    settings.IMAGE_PROVIDER = "openverse"
    assert isinstance(ImageGenerator().provider, OpenverseImageProvider)  # бесплатному — нет
    settings.IMAGE_PROVIDER = ""
    assert not ImageGenerator().is_configured


# --- OpenAI (мок HTTP) ---------------------------------------------------------------------------


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_openai_request_and_b64_response(settings):
    settings.IMAGE_MODEL, settings.IMAGE_SIZE, settings.IMAGE_QUALITY = "gpt-image-1", "1024x1024", "low"
    raw = png_bytes((10, 10))
    body = json.dumps({"data": [{"b64_json": base64.b64encode(raw).decode()}]}).encode()
    with mock.patch("urllib.request.urlopen", return_value=_Resp(body)) as urlopen:
        assert OpenAIImageProvider("sk-test").generate("a brick") == raw
    req = urlopen.call_args.args[0]
    assert req.full_url == "https://api.openai.com/v1/images/generations"
    assert req.get_header("Authorization") == "Bearer sk-test"
    payload = json.loads(req.data)
    assert payload == {"model": "gpt-image-1", "prompt": "a brick", "size": "1024x1024", "quality": "low", "n": 1}


@pytest.mark.parametrize("code, exc", [(429, ImageRateLimitError), (500, ImageGenerationError), (400, ImageGenerationError)])
def test_openai_http_errors(code, exc):
    error = urllib.error.HTTPError("u", code, "err", {}, io.BytesIO(b'{"error": "x"}'))
    with mock.patch("urllib.request.urlopen", side_effect=error), pytest.raises(exc):
        OpenAIImageProvider("sk-test").generate("a brick")


def test_openai_network_error():
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")), pytest.raises(ImageGenerationError):
        OpenAIImageProvider("sk-test").generate("a brick")


# --- Celery-задача: повторы ------------------------------------------------------------------------


def test_task_retries_on_api_error(cement):
    product, grade = cement
    with mock.patch.object(ImageGenerator, "generate", side_effect=ImageRateLimitError("429")), \
         mock.patch.object(generate_position_image, "retry", side_effect=Retry()) as retry:
        with pytest.raises(Retry):
            generate_position_image.run(product.pk, grade.pk)
    assert retry.call_args.kwargs["countdown"] == 60


def test_task_gives_up_after_three_retries(cement):
    product, grade = cement
    generate_position_image.push_request(retries=3)
    try:
        with mock.patch.object(ImageGenerator, "generate", side_effect=ImageGenerationError("boom")):
            assert generate_position_image.run(product.pk, grade.pk) == "failed"
    finally:
        generate_position_image.pop_request()


def test_task_skips_product_level_when_product_has_grades(cement):
    product, _grade = cement
    assert generate_position_image.run(product.pk) == "has-grades"
    assert generate_position_image.run(product.pk, None, True) == "placeholder"


def test_new_position_triggers_generation(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        product = ProductFactory()
    assert CatalogImage.objects.filter(product=product, grade=None).exists()
    with django_capture_on_commit_callbacks(execute=True):
        grade = GradeFactory(product=product)
    assert CatalogImage.objects.filter(product=product, grade=grade).exists()


# --- Команда ------------------------------------------------------------------------------------------


def test_command_limit_force_and_sync(cement):
    product, _grade = cement
    GradeFactory(product=product, name="М400")
    ProductFactory()  # товар без марок — тоже позиция
    call_command("generate_catalog_images", "--sync", "--limit", "2", stdout=io.StringIO())
    assert CatalogImage.objects.count() == 2
    call_command("generate_catalog_images", "--sync", stdout=io.StringIO())
    assert CatalogImage.objects.count() == 3
    before = {i.image.name for i in CatalogImage.objects.all()}
    call_command("generate_catalog_images", "--sync", "--force", "--limit", "1", stdout=io.StringIO())
    after = {i.image.name for i in CatalogImage.objects.all()}
    assert CatalogImage.objects.count() == 3
    assert len(before - after) == 1  # ровно одна картинка перерисована


def test_command_queues_via_celery(cement):
    with mock.patch.object(generate_position_image, "delay") as delay:
        call_command("generate_catalog_images", "--limit", "1", stdout=io.StringIO())
    delay.assert_called_once()


# --- Выбор картинки: дилерское > сгенерированное > заглушка ------------------------------------------


def _ai(product, grade=None):
    return ImageGenerator(FakeProvider()).generate(product, grade)


def test_choose_dealer_photo_first(cement):
    product, grade = cement
    _ai(product, grade)
    listing = ListingFactory(product=product, grade=grade)
    ListingPhoto.objects.create(listing=listing, image=image_file(), is_processed=True)
    img = choose_image(listing)
    assert img.is_dealer_photo and not img.is_example


def test_choose_generated_then_placeholder(cement):
    product, grade = cement
    listing = ListingFactory(product=product, grade=grade)
    img = choose_image(listing)
    assert img.is_placeholder and img.url == f"/catalog/placeholder/{product.pk}.svg?grade={grade.pk}"

    _ai(product)  # картинка товара (без марки) подходит и для марки
    img = choose_image(ListingFactory(product=product, grade=grade))
    assert img.is_example and not img.is_placeholder


def test_exact_grade_preferred_and_ai_beats_placeholder(cement):
    product, grade = cement
    ImageGenerator().save_placeholder(product, grade)  # без ключа — заглушка марки
    product_ai = _ai(product)
    assert catalog_image_for(product, grade.pk) == product_ai  # ИИ товара лучше заглушки марки
    grade_ai = ImageGenerator(FakeProvider()).generate(product, grade, force=True)
    assert catalog_image_for(product, grade.pk) == grade_ai


# --- Сайт -------------------------------------------------------------------------------------------


def test_catalog_shows_example_label_only_for_generated(client, cement):
    product, grade = cement
    _ai(product, grade)
    ListingFactory(product=product, grade=grade)
    html = client.get(reverse("listings:catalog")).content.decode()
    assert "Фото для примера" in html

    listing = product.listings.get()
    ListingPhoto.objects.create(listing=listing, image=image_file(), is_processed=True)
    html = client.get(reverse("listings:catalog")).content.decode()
    assert "Фото для примера" not in html


def test_placeholder_view_escapes_name(client):
    product = ProductFactory(name='<script>alert(1)</script> & Ко')
    response = client.get(reverse("catalog:placeholder", args=[product.pk]))
    assert response.status_code == 200 and response["Content-Type"].startswith("image/svg+xml")
    body = response.content.decode()
    assert "<script>" not in body and "&lt;script&gt;" in body


def test_dealer_cabinet_hint_without_photo(client):
    listing = ListingFactory()
    client.force_login(listing.dealer.user)
    html = client.get(reverse("listings:dealer_list")).content.decode()
    assert "Загрузите реальное фото" in html


# --- Админка ------------------------------------------------------------------------------------------


def test_admin_counter_regenerate_and_delete(client, superuser, cement):
    product, grade = cement
    image = _ai(product, grade)
    client.force_login(superuser)
    page = client.get(reverse("admin:catalog_catalogimage_changelist")).content.decode()
    assert "Позиций без картинки" in page

    with mock.patch.object(generate_position_image, "delay") as delay:
        client.post(reverse("admin:catalog_catalogimage_regenerate", args=[image.pk]))
    delay.assert_called_once_with(product.pk, grade.pk, True)

    path = Path(image.image.path)
    client.post(reverse("admin:catalog_catalogimage_delete", args=[image.pk]), {"post": "yes"})
    assert not CatalogImage.objects.exists()
    assert not path.exists()


def test_month_usage_counts_api_calls(cement):
    product, grade = cement
    _ai(product, grade)
    with pytest.raises(ImageGenerationError):
        ImageGenerator(FakeProvider(error=ImageGenerationError("x"))).generate(product, grade, force=True)
    assert imagegen.month_usage() == 2


# --- Openverse: бесплатные фото со свободной лицензией (мок HTTP) ---------------------------------


def _ov_item(n, **extra):
    item = {
        "id": f"id-{n}",
        "title": f"Cement bags {n}",
        "tags": [{"name": "construction"}],
        "url": f"https://upload.example/{n}.jpg",
        "thumbnail": f"https://api.openverse.example/{n}/thumb/",
        "creator": f"Автор {n}",
        "license": "by",
        "license_version": "2.0",
        "foreign_landing_url": f"https://commons.example/File:{n}",
    }
    item.update(extra)
    return item


def _fake_http(results, broken=()):
    calls = []

    by_id = {r["id"]: r for r in results}

    def fake(url, accept_json=False):
        calls.append(url)
        if url.startswith(OpenverseImageProvider.api + "?"):
            return json.dumps({"results": results}).encode()
        if url.startswith(OpenverseImageProvider.api):
            return json.dumps(by_id[url.rstrip("/").rsplit("/", 1)[-1]]).encode()
        if url in broken:
            raise ImageGenerationError("404")
        return png_bytes((800, 600))

    return fake, calls


def test_openverse_saves_real_photo_with_attribution(cement):
    product, grade = cement
    product.image_query = "cement bags"
    product.save()
    fake, calls = _fake_http([_ov_item(1), _ov_item(2)])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        image = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    search_url = calls[0]
    assert "q=cement+bags" in search_url and "license=by%2Cby-sa%2Ccc0%2Cpdm" in search_url
    assert "category=photograph" in search_url
    assert image.source == "stock" and not image.is_ai_generated and not image.is_placeholder
    assert image.author == "Автор 1" and image.license == "CC BY 2.0"
    assert image.source_url == "https://commons.example/File:1"
    assert image.credit == "Автор 1, CC BY 2.0"
    assert image.prompt == "search: cement bags"
    assert image.image.name.endswith(".webp")
    # бесплатный провайдер не тратит платный лимит
    assert imagegen.month_usage() == 0


def test_openverse_grades_get_different_photos(cement):
    product, grade = cement
    other = GradeFactory(product=product, name="М400")
    fake, _calls = _fake_http([_ov_item(1), _ov_item(2), _ov_item(3)])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        a = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
        b = ImageGenerator(OpenverseImageProvider()).generate(product, other)
    assert a.source_url != b.source_url


def test_openverse_falls_back_to_thumbnail_and_next_result(cement):
    product, grade = cement
    fake, calls = _fake_http(
        [_ov_item(1), _ov_item(2)],
        broken={"https://upload.example/1.jpg", "https://api.openverse.example/1/thumb/"},
    )
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        image = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    assert image.author == "Автор 2"


def test_openverse_no_results_puts_placeholder(cement):
    product, grade = cement
    fake, _calls = _fake_http([])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake), pytest.raises(ImageGenerationError):
        ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    assert CatalogImage.objects.get().is_placeholder


def test_public_domain_label(cement):
    product, grade = cement
    fake, _calls = _fake_http([_ov_item(1, license="pdm", license_version="1.0", creator="")])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        image = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    assert image.credit == "Public Domain"


def test_stock_photo_shows_example_label_and_credit(client, cement):
    product, grade = cement
    fake, _calls = _fake_http([_ov_item(7)])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    listing = ListingFactory(product=product, grade=grade)
    assert "Фото для примера" in client.get(reverse("listings:catalog")).content.decode()
    html = client.get(reverse("listings:detail", args=[listing.pk])).content.decode()
    assert "Автор 7, CC BY 2.0" in html and "https://commons.example/File:7" in html


def test_openverse_relevance_filter_and_stop_words():
    ok = {"title": "Stack of cement bags", "tags": []}
    tagged = {"title": "IMG_1234", "tags": [{"name": "cement"}]}
    off_topic = {"title": "Piping plover on the beach", "tags": []}
    weapon = {"title": "Soviet 100mm mortar", "tags": []}
    assert OpenverseImageProvider.is_relevant(ok, "cement bags")
    assert OpenverseImageProvider.is_relevant(tagged, "cement bags")
    assert not OpenverseImageProvider.is_relevant(off_topic, "pipes")
    assert not OpenverseImageProvider.is_relevant(weapon, "mortar")


def test_openverse_query_alternatives(cement):
    product, grade = cement
    product.image_query = "cement silo|cement bags"
    product.save()
    results_by_query = {"cement silo": [], "cement bags": [_ov_item(1), _ov_item(2)]}
    calls = []

    def fake(url, accept_json=False):
        calls.append(url)
        if url.startswith(OpenverseImageProvider.api + "?"):
            q = "cement silo" if "silo" in url else "cement bags"
            return json.dumps({"results": results_by_query[q]}).encode()
        return png_bytes((400, 300))

    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        image = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    assert "silo" in calls[0] and "bags" in calls[1]
    assert image.source == "stock"


def test_openverse_uses_curated_photo_ids(cement):
    product, grade = cement
    product.photo_ids = "id-5, id-6"
    product.save()
    fake, calls = _fake_http([_ov_item(5, title="whatever"), _ov_item(6)])
    with mock.patch.object(imagegen, "_http_get", side_effect=fake):
        image = ImageGenerator(OpenverseImageProvider()).generate(product, grade)
    assert not any("?" in c and c.startswith(OpenverseImageProvider.api) for c in calls)  # поиска не было
    assert image.author == "Автор 5"


def test_not_found_is_not_retried(cement):
    product, grade = cement
    with mock.patch.object(ImageGenerator, "generate", side_effect=imagegen.ImageNotFound("nothing")),          mock.patch.object(generate_position_image, "retry") as retry:
        assert generate_position_image.run(product.pk, grade.pk) == "not-found"
    retry.assert_not_called()
