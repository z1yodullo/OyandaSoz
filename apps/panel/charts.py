"""
Столбчатый график по дням — SVG на сервере (без JS-библиотек и CDN: совместим со строгим CSP).

Одна серия на график (заказы и доход — РАЗНЫЕ графики, без второй оси). Столбцы ≤ 24px,
скругление 4px сверху, у оси — прямые, зазор между столбцами; подпись значения — только у максимума;
подсказка при наведении — <title> у каждого столбца; рядом таблица с теми же числами.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.utils.formats import date_format, number_format

WIDTH = 600
HEIGHT = 170
TOP = 22  # место под подпись максимума
BOTTOM = 22  # место под даты
SLOT_GAP = 4
RADIUS = 4
MAX_BAR = 24


@dataclass
class Bar:
    path: str
    title: str
    x_center: float
    is_max: bool
    label: str
    slot_x: float = 0  # зона наведения — весь слот (больше самого столбца)
    slot_w: float = 0
    day_label: str = ""  # для таблицы под графиком


@dataclass
class BarChart:
    title: str
    bars: list
    ticks: list  # [(x, подпись даты)]
    baseline_y: float
    width: int = WIDTH
    height: int = HEIGHT
    empty: bool = False
    max_label: str = ""
    max_x: float = 0
    max_y: float = 0


def _column_path(x: float, y: float, w: float, base: float) -> str:
    h = base - y
    if h <= 0:
        return ""
    r = min(RADIUS, h, w / 2)
    return (
        f"M{x:.1f},{base:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
        f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{base:.1f} Z"
    )


def bar_chart(title: str, points: list, value_of, fmt) -> BarChart:
    """points — список с .day; value_of(point) → число; fmt(число) → подпись."""
    n = len(points)
    base = HEIGHT - BOTTOM
    plot_h = base - TOP
    slot = WIDTH / max(n, 1)
    bar_w = min(MAX_BAR, slot - SLOT_GAP)
    values = [Decimal(value_of(p) or 0) for p in points]
    top = max(values) if values else Decimal(0)
    chart = BarChart(title=title, bars=[], ticks=[], baseline_y=base, empty=top <= 0)
    max_index = values.index(top) if values and top > 0 else -1
    for i, (point, value) in enumerate(zip(points, values)):
        x = i * slot + (slot - bar_w) / 2
        y = base - (float(value) / float(top) * plot_h if top > 0 else 0)
        label = fmt(value)
        day = date_format(point.day, "j E, D")
        chart.bars.append(
            Bar(
                path=_column_path(x, y, bar_w, base),
                title=f"{day}: {label}",
                x_center=x + bar_w / 2,
                is_max=i == max_index,
                label=label,
                slot_x=i * slot,
                slot_w=slot,
                day_label=day,
            )
        )
        if i == max_index:
            chart.max_label, chart.max_x, chart.max_y = label, x + bar_w / 2, y - 6
    for i in sorted({0, n // 2, n - 1}) if n else []:
        chart.ticks.append((i * slot + slot / 2, date_format(points[i].day, "j b")))
    return chart


def fmt_int(value) -> str:
    return number_format(int(value), force_grouping=True)


def fmt_money(value) -> str:
    return number_format(Decimal(value).quantize(Decimal("1")), force_grouping=True) + " сом."


# --- Линейный (ступенчатый) график цен --------------------------------------------------------------

LINE_LEFT = 64  # место под подписи оси Y


@dataclass
class LineSeries:
    name: str
    path: str
    css: str  # классы stroke-*
    dashed: bool = False


@dataclass
class LineChart:
    title: str
    series: list
    y_ticks: list  # [(y, подпись)]
    x_ticks: list  # [(x, подпись)]
    rows: list  # [(день, [подписи значений по сериям])] — таблица под графиком
    names: list
    width: int = WIDTH
    height: int = HEIGHT
    empty: bool = False


def line_chart(title: str, days: list, series: list, fmt) -> LineChart:
    """
    Ступенчатый график (цена держится до следующего изменения). `series` — [(имя, [значение|None по дням], css,
    пунктир)]. Ось Y — от минимума до максимума с полями; дни без значения — разрыв линии.
    """
    values = [v for _n, vals, *_rest in series for v in vals if v is not None]
    chart = LineChart(title=title, series=[], y_ticks=[], x_ticks=[], rows=[], names=[s[0] for s in series],
                      empty=not values)
    n = len(days)
    if not values or not n:
        return chart
    low, high = float(min(values)), float(max(values))
    pad = (high - low) * 0.1 or max(high * 0.05, 1)
    low, high = max(low - pad, 0), high + pad
    base = HEIGHT - BOTTOM
    plot_w = WIDTH - LINE_LEFT - 8
    step = plot_w / max(n - 1, 1)

    def y_of(v):
        return base - (float(v) - low) / (high - low) * (base - TOP)

    for name, vals, css, *rest in series:
        parts, drawing = [], False
        for i, v in enumerate(vals):
            x = LINE_LEFT + i * step
            if v is None:
                drawing = False
                continue
            y = y_of(v)
            if not drawing:
                parts.append(f"M{x:.1f},{y:.1f}")
                drawing = True
            else:
                parts.append(f"H{x:.1f} V{y:.1f}")
        chart.series.append(LineSeries(name, " ".join(parts), css, bool(rest and rest[0])))
    for frac in (0, 0.5, 1):
        v = low + (high - low) * frac
        chart.y_ticks.append((y_of(v), fmt(Decimal(str(round(v, 2))))))
    for i in sorted({0, n // 2, n - 1}):
        chart.x_ticks.append((LINE_LEFT + i * step, date_format(days[i], "j b")))
    for i, day in enumerate(days):
        chart.rows.append((date_format(day, "j E"), [fmt(vals[i]) if vals[i] is not None else "—"
                                                     for _n, vals, *_r in series]))
    return chart


def fmt_price(value) -> str:
    return number_format(Decimal(value).quantize(Decimal("0.01")), decimal_pos=2, force_grouping=True) + " сом."
