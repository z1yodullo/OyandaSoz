"""
Описание калькуляторов: форма, формула, стартовые нормы и материалы.

Стартовые значения — типовые справочные нормы. В БД они попадают один раз (`services.sync_calculators`,
вызывается из `seed_initial_data`) и дальше правятся модератором в панели — код их не перезаписывает.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from . import formulas as f
from . import forms as cf

D = Decimal


@dataclass(frozen=True)
class NormSpec:
    key: str
    label: str
    value: Decimal
    unit: str


@dataclass(frozen=True)
class MaterialSpec:
    """
    Материал результата и его связь со справочником по умолчанию.
    `pack_size` — сколько базовых единиц в одной единице справочника (мешок цемента = 50 кг);
    `step` — шаг округления вверх в единицах справочника (1 — целые мешки, 0.1 — десятые м³).
    """

    code: str
    label: str
    base_unit: str
    pack_size: Decimal
    pack_label: str
    step: Decimal
    product: str = ""  # название товара стартового справочника (связь ставится, если товар найден)
    grade: str = ""


@dataclass(frozen=True)
class CalcSpec:
    slug: str
    title: str
    description: str
    icon: str  # имя иконки ui_icon
    form: type
    compute: object
    reserve: Decimal
    norms: list[NormSpec] = field(default_factory=list)
    materials: list[MaterialSpec] = field(default_factory=list)


CEMENT = MaterialSpec("cement", "Цемент", "кг", D("50"), "мешок 50 кг", D("1"), "Цемент (мешок 50 кг)", "М400 (ПЦ 400-Д20)")
SAND = MaterialSpec("sand", "Песок", "м³", D("1"), "м³", D("0.1"), "Песок речной")


def _brick_norms():
    per_m2 = {
        "single": {"half": 51, "one": 102, "one_half": 153, "two": 204},
        "one_half": {"half": 39, "one": 78, "one_half": 117, "two": 156},
        "double": {"half": 26, "one": 52, "one_half": 78, "two": 104},
    }
    norms = []
    for kind, values in per_m2.items():
        for thickness, value in values.items():
            norms.append(NormSpec(f"bricks_per_m2_{kind}_{thickness}",
                                  f"Кирпичей на 1 м² стены: {f.BRICK_TYPES[kind]}, {f.MASONRY_LABELS[thickness]}",
                                  D(value), "шт/м²"))
    for kind, value in (("single", "0.23"), ("one_half", "0.20"), ("double", "0.16")):
        norms.append(NormSpec(f"mortar_m3_per_m3_{kind}", f"Раствора на 1 м³ кладки: {f.BRICK_TYPES[kind]}",
                              D(value), "м³/м³"))
    norms += [
        NormSpec("mortar_cement_kg_per_m3", "Цемента на 1 м³ кладочного раствора", D("320"), "кг/м³"),
        NormSpec("mortar_sand_m3_per_m3", "Песка на 1 м³ кладочного раствора", D("1.10"), "м³/м³"),
    ]
    return norms


def _concrete_norms():
    table = {  # цемент М400, кг / песок, м³ / щебень, м³ — на 1 м³ бетона
        "m100": ("220", "0.70", "0.84"), "m150": ("250", "0.66", "0.84"), "m200": ("290", "0.62", "0.83"),
        "m250": ("330", "0.58", "0.82"), "m300": ("380", "0.55", "0.81"), "m350": ("420", "0.50", "0.80"),
        "m400": ("480", "0.45", "0.79"),
    }
    norms = []
    for grade, (cement, sand, gravel) in table.items():
        title = f.CONCRETE_GRADES[grade]
        norms += [
            NormSpec(f"cement_kg_{grade}", f"{title}: цемента на 1 м³", D(cement), "кг/м³"),
            NormSpec(f"sand_m3_{grade}", f"{title}: песка на 1 м³", D(sand), "м³/м³"),
            NormSpec(f"gravel_m3_{grade}", f"{title}: щебня на 1 м³", D(gravel), "м³/м³"),
        ]
    norms += [
        NormSpec("sand_t_per_m3", "Насыпная плотность песка", D("1.5"), "т/м³"),
        NormSpec("gravel_t_per_m3", "Насыпная плотность щебня", D("1.4"), "т/м³"),
    ]
    return norms


CALCULATORS: list[CalcSpec] = [
    CalcSpec(
        "brick", "Кирпич", "Кирпич, цемент и песок для кладки стен с вычетом окон и дверей.", "building",
        cf.BrickForm, f.brick, D("5"), _brick_norms(),
        [MaterialSpec("brick", "Кирпич", "шт", D("1"), "шт", D("1"), "Кирпич жжёный (красный)"), CEMENT, SAND],
    ),
    CalcSpec(
        "gasblock", "Газоблок", "Газоблоки в м³ и штуках, клей для тонкошовной кладки.", "cube",
        cf.GasblockForm, f.gasblock, D("5"),
        [NormSpec("glue_kg_per_m3", "Клея на 1 м³ кладки", D("25"), "кг/м³")],
        [
            MaterialSpec("block", "Газоблок", "м³", D("1"), "м³", D("0.01"), "Блок газобетонный"),
            MaterialSpec("block_glue", "Клей для газоблока", "кг", D("25"), "мешок 25 кг", D("1")),
        ],
    ),
    CalcSpec(
        "concrete", "Бетон", "Цемент, песок и щебень на объём бетона нужной марки — или готовый бетон.", "cube",
        cf.ConcreteForm, f.concrete, D("5"), _concrete_norms(),
        [
            CEMENT, SAND,
            MaterialSpec("gravel", "Щебень", "м³", D("1"), "м³", D("0.1"), "Щебень", "фр. 5–20"),
            MaterialSpec("ready_concrete", "Бетон товарный", "м³", D("1"), "м³", D("0.1"), "Бетон товарный"),
        ],
    ),
    CalcSpec(
        "mortar", "Кладочный раствор", "Цемент и песок для раствора нужной пропорции.", "cube",
        cf.MortarForm, f.mortar, D("5"),
        [
            norm
            for key, (cement, sand) in {"p3": ("460", "1.05"), "p4": ("360", "1.10"),
                                        "p5": ("295", "1.12"), "p6": ("250", "1.14")}.items()
            for norm in (
                NormSpec(f"cement_kg_{key}", f"Раствор {f.MORTAR_PROPORTIONS[key]}: цемента на 1 м³", D(cement), "кг/м³"),
                NormSpec(f"sand_m3_{key}", f"Раствор {f.MORTAR_PROPORTIONS[key]}: песка на 1 м³", D(sand), "м³/м³"),
            )
        ],
        [CEMENT, SAND],
    ),
    CalcSpec(
        "plaster", "Штукатурка", "Сухая смесь на стены по толщине слоя, проёмы вычитаются.", "square",
        cf.PlasterForm, f.plaster, D("10"),
        [
            NormSpec("gypsum_kg_per_m2_mm", "Гипсовая: расход на 1 м² при слое 1 мм", D("0.9"), "кг/м²·мм"),
            NormSpec("cement_kg_per_m2_mm", "Цементная: расход на 1 м² при слое 1 мм", D("1.7"), "кг/м²·мм"),
        ],
        [
            MaterialSpec("plaster_gypsum", "Штукатурка гипсовая", "кг", D("30"), "мешок 30 кг", D("1"),
                         "Штукатурка гипсовая (мешок 30 кг)"),
            MaterialSpec("plaster_cement", "Штукатурка цементная", "кг", D("25"), "мешок 25 кг", D("1")),
        ],
    ),
    CalcSpec(
        "tile-glue", "Плиточный клей", "Клей по площади и размеру плитки (зубчатый шпатель).", "square",
        cf.TileGlueForm, f.tile_glue, D("10"),
        [
            NormSpec("kg_per_m2_upto10", "Плитка до 10 см (шпатель 4 мм)", D("1.7"), "кг/м²"),
            NormSpec("kg_per_m2_s10_30", "Плитка 10–30 см (шпатель 6 мм)", D("3.0"), "кг/м²"),
            NormSpec("kg_per_m2_s30_40", "Плитка 30–40 см (шпатель 8 мм)", D("4.2"), "кг/м²"),
            NormSpec("kg_per_m2_s40_60", "Плитка 40–60 см (шпатель 10 мм)", D("5.1"), "кг/м²"),
            NormSpec("kg_per_m2_over60", "Плитка больше 60 см (шпатель 12 мм)", D("6.5"), "кг/м²"),
        ],
        [MaterialSpec("tile_glue", "Плиточный клей", "кг", D("25"), "мешок 25 кг", D("1"),
                      "Клей для плитки (мешок 25 кг)")],
    ),
    CalcSpec(
        "screed", "Стяжка", "Цемент и песок или готовая смесь на стяжку пола.", "square",
        cf.ScreedForm, f.screed, D("5"),
        [
            NormSpec("cement_kg_per_m3", "Цемента на 1 м³ стяжки (1:3)", D("400"), "кг/м³"),
            NormSpec("sand_m3_per_m3", "Песка на 1 м³ стяжки", D("1.10"), "м³/м³"),
            NormSpec("mix_kg_per_m2_mm", "Готовая смесь: расход на 1 м² при слое 1 мм", D("1.8"), "кг/м²·мм"),
        ],
        [CEMENT, SAND, MaterialSpec("screed_mix", "Смесь для стяжки", "кг", D("40"), "мешок 40 кг", D("1"))],
    ),
    CalcSpec(
        "insulation", "Утеплитель", "Объём утеплителя и число упаковок по площади и толщине.", "home",
        cf.InsulationForm, f.insulation, D("5"),
        [
            NormSpec("pack_m3_wool", "Минвата: объём одной упаковки", D("0.3"), "м³"),
            NormSpec("pack_m3_eps", "Пенопласт: объём одной упаковки", D("0.5"), "м³"),
            NormSpec("pack_m3_xps", "XPS: объём одной упаковки", D("0.3"), "м³"),
        ],
        [
            MaterialSpec("insulation_wool", "Минеральная вата", "м³", D("1"), "м³", D("0.01"), "Минеральная вата"),
            MaterialSpec("insulation_eps", "Пенопласт", "м³", D("1"), "м³", D("0.01"), "Пенопласт (ППС)"),
            MaterialSpec("insulation_xps", "XPS", "м³", D("1"), "м³", D("0.01"), "Пенополистирол экструдированный (XPS)"),
        ],
    ),
    CalcSpec(
        "roofing", "Кровля", "Профнастил, металлочерепица или шифер с учётом уклона и нахлёста.", "home",
        cf.RoofingForm, f.roofing, D("10"),
        [
            NormSpec("overlap_profnastil", "Профнастил: коэффициент нахлёста", D("1.15"), "×"),
            NormSpec("overlap_metal_tile", "Металлочерепица: коэффициент нахлёста", D("1.20"), "×"),
            NormSpec("slate_useful_m2_per_sheet", "Шифер: полезная площадь листа с нахлёстом", D("1.6"), "м²"),
        ],
        [
            MaterialSpec("profnastil", "Профнастил", "м²", D("1"), "м²", D("1"), "Профнастил"),
            MaterialSpec("metal_tile", "Металлочерепица", "м²", D("1"), "м²", D("1"), "Металлочерепица"),
            MaterialSpec("slate", "Шифер", "лист", D("1"), "лист", D("1"), "Шифер"),
        ],
    ),
    CalcSpec(
        "drywall", "Гипсокартон", "Листы, профиль и саморезы для стен и потолков.", "square",
        cf.DrywallForm, f.drywall, D("10"),
        [
            NormSpec("sheet_m2", "Площадь листа (1,2 × 2,5 м)", D("3.0"), "м²"),
            NormSpec("profile_main_m_per_m2_wall", "Стена: профиля ПС на 1 м²", D("2.0"), "м/м²"),
            NormSpec("profile_guide_m_per_m2_wall", "Стена: профиля ПН на 1 м²", D("0.7"), "м/м²"),
            NormSpec("profile_main_m_per_m2_ceiling", "Потолок: профиля ПП на 1 м²", D("3.2"), "м/м²"),
            NormSpec("profile_guide_m_per_m2_ceiling", "Потолок: профиля ПН на 1 м²", D("0.4"), "м/м²"),
            NormSpec("screws_per_m2", "Саморезов на 1 м² одного слоя", D("30"), "шт/м²"),
        ],
        [
            MaterialSpec("drywall", "Гипсокартон", "лист", D("1"), "лист", D("1")),
            MaterialSpec("profile_main", "Профиль ПС / ПП", "м", D("3"), "шт по 3 м", D("1")),
            MaterialSpec("profile_guide", "Профиль ПН", "м", D("3"), "шт по 3 м", D("1")),
            MaterialSpec("screws", "Саморезы", "шт", D("1"), "шт", D("1")),
        ],
    ),
    CalcSpec(
        "paint", "Краска", "Краска на стены по числу слоёв, проёмы вычитаются.", "square",
        cf.PaintForm, f.paint, D("10"),
        [
            NormSpec("l_per_m2_interior", "Интерьерная: расход на 1 м² за слой", D("0.12"), "л/м²"),
            NormSpec("l_per_m2_facade", "Фасадная: расход на 1 м² за слой", D("0.15"), "л/м²"),
        ],
        [
            MaterialSpec("paint_interior", "Краска интерьерная", "л", D("10"), "ведро 10 л", D("1")),
            MaterialSpec("paint_facade", "Краска фасадная", "л", D("10"), "ведро 10 л", D("1")),
        ],
    ),
]

BY_SLUG = {spec.slug: spec for spec in CALCULATORS}
