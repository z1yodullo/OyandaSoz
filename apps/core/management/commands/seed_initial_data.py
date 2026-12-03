"""
Начальные данные. Безопасно запускать при каждом старте контейнера:
fixture загружается, только если таблица пуста, поэтому правки админа не затираются.
Периодические задачи создаются по имени, только если их ещё нет.
"""

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django_celery_beat.models import CrontabSchedule, IntervalSchedule, PeriodicTask

from apps.calculators.services import sync_calculators
from apps.finance.models import ExpenseCategory
from apps.catalog.models import Category, Product, PromptTemplate
from apps.core.models import District

# Периодические задачи по умолчанию. После создания расписание правится в админке.
# Либо "every"+"period" (интервал), либо "crontab" (время дня).
PERIODIC_TASKS = [
    {
        "name": "Проверка актуальности цен (правило 5/7 дней)",
        "task": "apps.listings.tasks.check_listing_freshness",
        "every": 1,
        "period": IntervalSchedule.HOURS,
    },
    {
        "name": "Снятие верификации с просроченным паспортом",
        "task": "apps.accounts.tasks.expire_outdated_passports",
        "crontab": {"minute": "0", "hour": "6"},  # каждый день в 06:00 по Душанбе
    },
    {
        "name": "Пересчёт рейтингов и уровней дилеров",
        "task": "apps.ratings.tasks.recalc_all_dealers",
        "crontab": {"minute": "0", "hour": "3"},  # каждый день в 03:00 по Душанбе
    },
    {
        # сигнал жизни: нет отметки дольше 15 мин — плашка у суперадмина (apps/core/alerts.py)
        "name": "Сигнал жизни фоновых задач",
        "task": "apps.core.tasks.heartbeat",
        "every": 5,
        "period": IntervalSchedule.MINUTES,
    },
]


# Иконка заглушки и «как выглядит товар» для промпта — по slug категории стартового справочника.
# Создаются только если их ещё нет: правки админа не затираются.
CATEGORY_IMAGE_DEFAULTS = {
    "cement-dry-mixes": ("🪣", "a 50 kg multi-layer paper bag standing upright"),
    "rebar-metal": ("🔩", "a tied bundle of long steel rods or metal profiles"),
    "bricks-blocks": ("🧱", "a neat stack of bricks or blocks on a wooden pallet"),
    "sand-gravel": ("⛰️", "a pile of loose bulk material on the ground"),
    "concrete-mortar": ("🏗️", "fresh ready-mix concrete poured from a mixer chute"),
    "insulation": ("🧶", "rolls and slabs of insulation wrapped in plastic film"),
    "roofing": ("🏠", "a stack of roofing sheets"),
    "pipes-plumbing": ("🚰", "several pipes and fittings neatly arranged"),
    "electrical": ("🔌", "a coil of electrical cable with a few electrical components"),
    "lumber": ("🪵", "a stack of sawn timber boards"),
}


# Английский запрос для поиска фото-примера (Openverse) — по названию товара стартового справочника.
PRODUCT_IMAGE_QUERIES = {
    "Цемент (мешок 50 кг)": "cement bags",
    "Цемент навалом": "bulk cement",
    "Штукатурка гипсовая (мешок 30 кг)": "gypsum plaster bag",
    "Клей для плитки (мешок 25 кг)": "tile adhesive",
    "Шпаклёвка (мешок 25 кг)": "wall putty",
    "Арматура A500C (рифлёная)": "rebar",
    "Арматура A240 (гладкая)": "steel round bars",
    "Проволока вязальная": "tie wire",
    "Уголок стальной": "steel angle",
    "Швеллер": "steel channel beam",
    "Труба профильная": "square steel tube",
    "Кирпич жжёный (красный)": "red bricks",
    "Блок газобетонный": "aerated concrete block",
    "Пеноблок": "foam concrete blocks",
    "Шлакоблок": "cinder blocks",
    "Песок речной": "river sand",
    "Песок горный": "sand pile",
    "Щебень": "crushed stone",
    "Гравий": "gravel",
    "ПГС (песчано-гравийная смесь)": "sand and gravel",
    "Бетон товарный": "concrete mixer truck",
    "Раствор кладочный": "mortar",
    "Минеральная вата": "mineral wool insulation",
    "Пенопласт (ППС)": "polystyrene foam",
    "Пенополистирол экструдированный (XPS)": "extruded polystyrene",
    "Профнастил": "corrugated metal sheet",
    "Металлочерепица": "metal roof tiles",
    "Шифер": "corrugated roofing sheets",
    "Рубероид": "roofing felt",
    "Труба полипропиленовая (PPR)": "PPR pipe",
    "Труба канализационная ПВХ": "PVC pipe",
    "Труба стальная водогазопроводная": "galvanized steel pipe",
    "Кабель ВВГнг": "electrical cable",
    "Провод ПВС": "electrical wire",
    "Гофротруба ПВХ": "corrugated conduit",
    "Доска обрезная": "lumber boards",
    "Брус": "timber beams",
    "Фанера": "plywood",
    "OSB-плита": "OSB board",
}


def _seed_product_queries():
    filled = 0
    for product in Product.objects.filter(name__in=PRODUCT_IMAGE_QUERIES, image_query=""):
        product.image_query = PRODUCT_IMAGE_QUERIES[product.name]
        product.save(update_fields=["image_query"])
        filled += 1
    return filled


def _seed_category_images():
    created = 0
    for category in Category.objects.filter(slug__in=CATEGORY_IMAGE_DEFAULTS):
        icon, packaging = CATEGORY_IMAGE_DEFAULTS[category.slug]
        if category.icon == "📦":
            category.icon = icon
            category.save(update_fields=["icon"])
        _tpl, was_created = PromptTemplate.objects.get_or_create(category=category, defaults={"packaging": packaging})
        created += was_created
    return created


# Категории расходов кассы по умолчанию (правятся суперадмином в Django admin)
EXPENSE_CATEGORIES = ["Транспорт и доставка", "Погрузка и разгрузка", "Аренда", "Связь", "Хозяйственные", "Прочее"]


def _schedule_kwargs(spec):
    if "crontab" in spec:
        crontab, _ = CrontabSchedule.objects.get_or_create(
            day_of_week="*", day_of_month="*", month_of_year="*",
            timezone=settings.TIME_ZONE, **spec["crontab"],
        )
        return {"crontab": crontab}
    interval, _ = IntervalSchedule.objects.get_or_create(every=spec["every"], period=spec["period"])
    return {"interval": interval}


class Command(BaseCommand):
    help = "Загружает районы, справочник и периодические задачи, если их ещё нет."

    def handle(self, *args, **options):
        if not District.objects.exists():
            call_command("loaddata", "districts", verbosity=0)
            self.stdout.write("Районы загружены")
        if not Category.objects.exists():
            call_command("loaddata", "catalog_initial", verbosity=0)
            self.stdout.write("Справочник загружен")

        if n := _seed_category_images():
            self.stdout.write(f"Шаблоны промптов для картинок: {n}")
        if n := _seed_product_queries():
            self.stdout.write(f"Поисковые запросы фото для товаров: {n}")

        if not ExpenseCategory.objects.exists():
            for i, name in enumerate(EXPENSE_CATEGORIES):
                ExpenseCategory.objects.create(name=name, order=i)
            self.stdout.write("Категории расходов созданы")

        # калькуляторы: недостающие нормы и материалы (правки модератора не затираются)
        if n := sync_calculators():
            self.stdout.write(f"Калькуляторы: создано записей {n}")

        for spec in PERIODIC_TASKS:
            if PeriodicTask.objects.filter(name=spec["name"]).exists():
                continue
            PeriodicTask.objects.create(name=spec["name"], task=spec["task"], **_schedule_kwargs(spec))
            self.stdout.write(f"Периодическая задача создана: {spec['name']}")

        self.stdout.write(self.style.SUCCESS("Начальные данные на месте"))
