"""
Формулы строительных калькуляторов — чистые функции без базы данных.

Каждая функция получает:
- `data` — очищенные данные формы (Decimal / str / int);
- `norms` — нормы расхода {ключ: Decimal} (из БД, `Norm`; модератор правит их в панели);
- `reserve` — запас в процентах (Decimal).

и возвращает `CalcResult`: строки материалов в БАЗОВЫХ единицах (кг, м³, шт, м², л, м) уже с запасом
и справочные величины (площадь, объём). Перевод в единицы справочника (мешки, листы, тонны) и цены —
в `services.py` по настройкам материала (`CalcMaterial`).

В коде — только геометрия и размеры (толщина кладки в метрах, размер блока); всё, что является нормой
расхода, берётся из `norms`.
"""

import math
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
THOUSAND = Decimal("1000")


class CalcError(ValueError):
    """Входные данные не имеют смысла (например, проёмы больше стены). Текст показывается в форме."""


@dataclass
class Line:
    """Строка результата: сколько материала нужно (базовая единица, с запасом)."""

    code: str  # код материала (`CalcMaterial.code`); "" — справочная строка без связи со справочником
    label: str
    amount: Decimal
    unit: str
    grade_hint: str = ""  # подсказка марки («М200») — для выбора марки в справочнике
    optional: bool = False  # альтернатива (например, готовый бетон вместо самозамеса) — не в итоге
    note: str = ""
    step: Decimal | None = None  # для справочных строк — шаг округления вверх (1 — целые штуки)


@dataclass
class CalcResult:
    lines: list[Line] = field(default_factory=list)
    info: list[tuple[str, Decimal, str]] = field(default_factory=list)  # (подпись, значение, единица)


# --- Помощники ---------------------------------------------------------------------------------------


def d(value) -> Decimal:
    """Число в Decimal (float — через строку, чтобы не тащить двоичный хвост)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(value)


def q3(value: Decimal) -> Decimal:
    return d(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def ceil_to(value: Decimal, step: Decimal) -> Decimal:
    """Округление ВВЕРХ до шага (1 — целые, 0.1 — десятые). Мешков, листов и банок нужно не меньше."""
    if step <= 0:
        return value
    return (d(value) / step).to_integral_value(rounding=ROUND_CEILING) * step


def with_reserve(amount: Decimal, reserve: Decimal) -> Decimal:
    return q3(d(amount) * (ONE + d(reserve) / HUNDRED))


def opening_area(data) -> Decimal:
    """Площадь проёмов: окна и двери (ширина × высота × количество)."""
    windows = d(data.get("windows_count") or 0) * d(data.get("window_width") or 0) * d(data.get("window_height") or 0)
    doors = d(data.get("doors_count") or 0) * d(data.get("door_width") or 0) * d(data.get("door_height") or 0)
    return windows + doors


def net_wall_area(data) -> Decimal:
    """Площадь стен за вычетом окон и дверей."""
    gross = d(data["wall_length"]) * d(data["wall_height"])
    openings = opening_area(data)
    if openings >= gross:
        raise CalcError("Окна и двери занимают всю стену или больше — проверьте размеры.")
    return gross - openings


def _material(code, label, amount, unit, reserve, **kwargs) -> Line:
    return Line(code=code, label=label, amount=with_reserve(amount, reserve), unit=unit, **kwargs)


# --- 1. Кирпич ---------------------------------------------------------------------------------------

BRICK_TYPES = {"single": "одинарный 250×120×65", "one_half": "полуторный 250×120×88", "double": "двойной 250×120×138"}
# толщина стены в метрах (геометрия, не норма расхода)
MASONRY_THICKNESS = {"half": Decimal("0.12"), "one": Decimal("0.25"), "one_half": Decimal("0.38"), "two": Decimal("0.51")}
MASONRY_LABELS = {"half": "в ½ кирпича (120 мм)", "one": "в 1 кирпич (250 мм)",
                  "one_half": "в 1½ кирпича (380 мм)", "two": "в 2 кирпича (510 мм)"}


def brick(data, norms, reserve) -> CalcResult:
    area = net_wall_area(data)
    kind, thickness = data["brick_type"], data["thickness"]
    volume = area * MASONRY_THICKNESS[thickness]
    mortar = volume * norms[f"mortar_m3_per_m3_{kind}"]
    result = CalcResult(info=[
        ("Площадь кладки без проёмов", q3(area), "м²"),
        ("Объём кладки", q3(volume), "м³"),
        ("Раствор", q3(mortar), "м³"),
    ])
    result.lines = [
        _material("brick", "Кирпич", area * norms[f"bricks_per_m2_{kind}_{thickness}"], "шт", reserve),
        _material("cement", "Цемент для раствора", mortar * norms["mortar_cement_kg_per_m3"], "кг", reserve),
        _material("sand", "Песок для раствора", mortar * norms["mortar_sand_m3_per_m3"], "м³", reserve),
    ]
    return result


# --- 2. Газоблок -------------------------------------------------------------------------------------

BLOCK_LENGTH = Decimal("0.6")  # стандартная длина блока, м


def gasblock(data, norms, reserve) -> CalcResult:
    area = net_wall_area(data)
    thickness = d(data["thickness_mm"]) / THOUSAND
    height = d(data["block_height_mm"]) / THOUSAND
    volume = area * thickness
    pieces = ceil_to(with_reserve(area / (BLOCK_LENGTH * height), reserve), ONE)
    return CalcResult(
        info=[("Площадь стен без проёмов", q3(area), "м²"), ("Объём кладки", q3(volume), "м³")],
        lines=[
            _material("block", "Газоблок", volume, "м³", reserve,
                      note=f"≈ {pieces} шт размером 600×{data['block_height_mm']}×{data['thickness_mm']} мм"),
            _material("block_glue", "Клей для газоблока", volume * norms["glue_kg_per_m3"], "кг", reserve),
        ],
    )


# --- 3. Бетон ----------------------------------------------------------------------------------------

CONCRETE_GRADES = {"m100": "М100", "m150": "М150", "m200": "М200", "m250": "М250",
                   "m300": "М300", "m350": "М350", "m400": "М400"}


def concrete_volume(data) -> Decimal:
    if data.get("volume"):
        return d(data["volume"])
    dims = [data.get("length"), data.get("width"), data.get("height")]
    if all(dims):
        return d(dims[0]) * d(dims[1]) * d(dims[2])
    raise CalcError("Укажите объём или все три размера: длину, ширину и высоту.")


def concrete(data, norms, reserve) -> CalcResult:
    volume = concrete_volume(data)
    grade = data["grade"]
    title = CONCRETE_GRADES[grade]
    sand = volume * norms[f"sand_m3_{grade}"]
    gravel = volume * norms[f"gravel_m3_{grade}"]
    sand_t = q3(with_reserve(sand, reserve) * norms["sand_t_per_m3"])
    gravel_t = q3(with_reserve(gravel, reserve) * norms["gravel_t_per_m3"])
    return CalcResult(
        info=[("Объём бетона", q3(volume), "м³")],
        lines=[
            _material("cement", f"Цемент (для бетона {title})", volume * norms[f"cement_kg_{grade}"], "кг", reserve),
            _material("sand", "Песок", sand, "м³", reserve, note=f"≈ {sand_t} т"),
            _material("gravel", "Щебень", gravel, "м³", reserve, note=f"≈ {gravel_t} т"),
            _material("ready_concrete", f"Или готовый бетон {title}", volume, "м³", reserve,
                      grade_hint=title, optional=True, note="вместо цемента, песка и щебня"),
        ],
    )


# --- 4. Кладочный раствор ----------------------------------------------------------------------------

MORTAR_PROPORTIONS = {"p3": "1:3", "p4": "1:4", "p5": "1:5", "p6": "1:6"}


def mortar(data, norms, reserve) -> CalcResult:
    volume = d(data["volume"])
    p = data["proportion"]
    return CalcResult(
        info=[("Объём раствора", q3(volume), "м³")],
        lines=[
            _material("cement", f"Цемент (раствор {MORTAR_PROPORTIONS[p]})", volume * norms[f"cement_kg_{p}"],
                      "кг", reserve),
            _material("sand", "Песок", volume * norms[f"sand_m3_{p}"], "м³", reserve),
        ],
    )


# --- 5. Штукатурка -----------------------------------------------------------------------------------

PLASTER_KINDS = {"gypsum": "гипсовая", "cement": "цементная"}


def plaster(data, norms, reserve) -> CalcResult:
    area = net_wall_area(data)
    kind = data["kind"]
    amount = area * d(data["thickness_mm"]) * norms[f"{kind}_kg_per_m2_mm"]
    return CalcResult(
        info=[("Площадь без проёмов", q3(area), "м²")],
        lines=[_material(f"plaster_{kind}", f"Штукатурка {PLASTER_KINDS[kind]}", amount, "кг", reserve)],
    )


# --- 6. Плиточный клей -------------------------------------------------------------------------------

TILE_SIZES = {"upto10": "до 10 см (мозаика)", "s10_30": "10–30 см", "s30_40": "30–40 см",
              "s40_60": "40–60 см", "over60": "больше 60 см"}


def tile_glue(data, norms, reserve) -> CalcResult:
    area = d(data["area"])
    return CalcResult(
        info=[("Площадь укладки", q3(area), "м²")],
        lines=[_material("tile_glue", "Плиточный клей", area * norms[f"kg_per_m2_{data['tile_size']}"], "кг", reserve)],
    )


# --- 7. Стяжка ---------------------------------------------------------------------------------------

SCREED_KINDS = {"cement_sand": "цемент + песок", "mix": "готовая сухая смесь"}


def screed(data, norms, reserve) -> CalcResult:
    area = d(data["area"])
    volume = area * d(data["thickness_mm"]) / THOUSAND
    result = CalcResult(info=[("Площадь", q3(area), "м²"), ("Объём стяжки", q3(volume), "м³")])
    if data["kind"] == "mix":
        amount = area * d(data["thickness_mm"]) * norms["mix_kg_per_m2_mm"]
        result.lines = [_material("screed_mix", "Смесь для стяжки", amount, "кг", reserve)]
    else:
        result.lines = [
            _material("cement", "Цемент", volume * norms["cement_kg_per_m3"], "кг", reserve),
            _material("sand", "Песок", volume * norms["sand_m3_per_m3"], "м³", reserve),
        ]
    return result


# --- 8. Утеплитель -----------------------------------------------------------------------------------

INSULATION_KINDS = {"wool": "Минеральная вата", "eps": "Пенопласт (ППС)", "xps": "Экструдированный пенополистирол (XPS)"}


def insulation(data, norms, reserve) -> CalcResult:
    area = d(data["area"])
    kind = data["kind"]
    volume = with_reserve(area * d(data["thickness_mm"]) / THOUSAND, reserve)
    packs = ceil_to(volume / norms[f"pack_m3_{kind}"], ONE)
    return CalcResult(
        info=[("Площадь утепления", q3(area), "м²")],
        lines=[Line(f"insulation_{kind}", INSULATION_KINDS[kind], volume, "м³", note=f"≈ {packs} упаковок")],
    )


# --- 9. Кровля ---------------------------------------------------------------------------------------

ROOF_MATERIALS = {"profnastil": "Профнастил", "metal_tile": "Металлочерепица", "slate": "Шифер"}


def roof_area(data) -> Decimal:
    """Площадь кровли: длина × ширина ската по уклону × число скатов. Ширина задана по горизонтали."""
    angle = float(data.get("angle") or 0)
    slope_width = d(data["span"]) / d(math.cos(math.radians(angle)))
    return d(data["length"]) * slope_width * d(data["slopes"])


def roofing(data, norms, reserve) -> CalcResult:
    area = roof_area(data)
    material = data["material"]
    result = CalcResult(info=[("Площадь кровли по уклону", q3(area), "м²")])
    if material == "slate":
        sheets = area / norms["slate_useful_m2_per_sheet"]
        result.lines = [_material("slate", "Шифер", sheets, "лист", reserve)]
    else:
        coverage = area * norms[f"overlap_{material}"]
        result.lines = [_material(material, ROOF_MATERIALS[material], coverage, "м²", reserve,
                                  note="с учётом нахлёста листов")]
    return result


# --- 10. Гипсокартон ---------------------------------------------------------------------------------

DRYWALL_SURFACES = {"wall": "стена / перегородка", "ceiling": "потолок"}


def drywall(data, norms, reserve) -> CalcResult:
    area = d(data["area"])
    layers = d(data["layers"])
    surface = data["surface"]
    return CalcResult(
        info=[("Площадь", q3(area), "м²")],
        lines=[
            _material("drywall", "Гипсокартон", area * layers / norms["sheet_m2"], "лист", reserve),
            _material("profile_main", "Профиль стоечный / потолочный (ПС, ПП)",
                      area * norms[f"profile_main_m_per_m2_{surface}"], "м", reserve),
            _material("profile_guide", "Профиль направляющий (ПН)",
                      area * norms[f"profile_guide_m_per_m2_{surface}"], "м", reserve),
            _material("screws", "Саморезы", area * layers * norms["screws_per_m2"], "шт", reserve),
        ],
    )


# --- 11. Краска --------------------------------------------------------------------------------------

PAINT_KINDS = {"interior": "интерьерная", "facade": "фасадная"}


def paint(data, norms, reserve) -> CalcResult:
    area = net_wall_area(data)
    kind = data["kind"]
    liters = area * d(data["layers"]) * norms[f"l_per_m2_{kind}"]
    return CalcResult(
        info=[("Площадь без проёмов", q3(area), "м²")],
        lines=[_material(f"paint_{kind}", f"Краска {PAINT_KINDS[kind]}", liters, "л", reserve)],
    )
