"""
Разбор поисковой фразы на правилах (без ИИ): «Цемент М500, 200 мешков до 12 000 сомони»,
«арматура 12 мм 3 тонны», «кирпич 5000 шт Сино», «семент м400 не дороже 60 за мешок».

Порядок: нормализация → бюджет → марка/сорт → количество и единица → район → товар/категория по словарю
(точное слово, общая основа, нечёткое совпадение для опечаток) → выбор товара по марке и единице.
Бюджет на всё количество пересчитывается в цену за единицу.

Модуль не ходит в БД: словарь (`Lexicon`) собирает `services.build_lexicon()` из справочника и синонимов.
"""

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from difflib import SequenceMatcher

# --- Нормализация ---------------------------------------------------------------------------------

# латинские буквы, похожие на кириллические, — к кириллице (A500C → а500с, M500 → м500)
_LOOKALIKE = str.maketrans({"a": "а", "c": "с", "e": "е", "m": "м", "o": "о", "p": "р", "x": "х", "k": "к",
                            "h": "н", "b": "в", "t": "т", "y": "у", "d": "д"})


def normalize(text: str) -> str:
    text = (text or "").lower().replace("ё", "е").replace(" ", " ").replace("–", "-").replace("—", "-")
    text = text.replace("³", "3").replace("²", "2").replace("×", "х")
    return re.sub(r"\s+", " ", text).strip()


def canon(token: str) -> str:
    """Ключ для сравнения марок и «кодов»: латиница → кириллица, без пробелов, точек, дефисов."""
    t = normalize(token).translate(_LOOKALIKE)
    t = re.sub(r"[\s.\-_/]", "", t)
    t = t.replace("ø", "ø").replace("⌀", "ø")
    # диаметр: д12 / ф12 / ø12 → ø12 (1–2 цифры); плотность д500 остаётся д500
    t = re.sub(r"^[дфø](\d{1,2})$", r"ø\1", t)
    return t


# --- Единицы ----------------------------------------------------------------------------------------

# каноническое имя единицы справочника → формы слова (регулярные выражения)
UNIT_FORMS = {
    "мешок": r"меш(?:ок|ка|ков|ки|ке|кам)?",
    "штука": r"шт(?:ук|уки|ука|уку)?\.?",
    "тонна": r"т(?:онн|онна|онны|онну|онн\.)?|тн",
    "килограмм": r"кг|килограмм\w*",
    "кубометр": r"м3|куб(?:а|ов|ометр\w*|ик\w*)?|кубометр\w*",
    "квадратный метр": r"м2|кв\.?\s?м|квадрат\w*",
    "погонный метр": r"(?:пог\.?\s?)?м(?:етр|етра|етров)?",
    "лист": r"лист(?:а|ов)?",
    "рулон": r"рулон(?:а|ов)?",
}
UNIT_SHORT = {"мешок": "мешков", "штука": "шт", "тонна": "т", "килограмм": "кг", "кубометр": "м³",
              "квадратный метр": "м²", "погонный метр": "м", "лист": "листов", "рулон": "рулонов"}
UNIT_PER = {"мешок": "мешок", "штука": "шт", "тонна": "т", "килограмм": "кг", "кубометр": "м³",
            "квадратный метр": "м²", "погонный метр": "м", "лист": "лист", "рулон": "рулон"}
_UNIT_ALT = "|".join(f"(?P<u_{i}>{rx})" for i, rx in enumerate(UNIT_FORMS.values()))
_UNIT_NAMES = list(UNIT_FORMS)

NUM = r"\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
CURRENCY = r"(?:сомони|сомон|смн|сом\.?|tjs|с\.)"


def to_decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(" ", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return None


def _unit_of(match) -> str | None:
    for i, name in enumerate(_UNIT_NAMES):
        if match.group(f"u_{i}"):
            return name
    return None


_BUDGET_RE = re.compile(
    rf"(?:(?P<kw>до|не\s+дороже|не\s+более|не\s+больше|дешевле|бюджет|максимум|макс\.?|в\s+пределах)"
    rf"|(?P<po>по))\s*(?P<num>{NUM})\s*(?P<cur>{CURRENCY})?"
    rf"(?:\s*(?:за|/)\s*(?:1\s*)?(?:(?P<unitword>ед\w*|единиц\w*)|{_UNIT_ALT}))?(?=\W|$)"
)
_QTY_RE = re.compile(rf"(?<![\w.,])(?P<num>{NUM})\s*(?:{_UNIT_ALT})(?=\W|$)")
_GRADE_RES = [
    re.compile(r"(?<!\w)[мm]\s?-?\s?\d{3}(?!\d)"),  # М400, m-500
    re.compile(r"(?<!\w)[аa]\s?-?\d{3}[сc]?(?!\w)"),  # А500С, A240
    re.compile(r"(?<!\w)[dдøф⌀]\s?\d{1,3}(?!\d)"),  # d12, ø12, ф10, D500
    re.compile(r"(?<!\w)(?:фр\.?|фракци\w*)?\s?\d{1,2}\s?-\s?\d{2,3}(?!\d)"),  # фр. 5-20
    re.compile(r"(?<![\w.,])\d{1,3}(?:[.,]\d+)?\s?мм(?!\w)"),  # 12 мм (диаметр или толщина)
    re.compile(r"(?<!\w)(?:ппс|xps|хрs|нс|с)\s?-?\s?\d{1,2}(?!\d)"),  # ППС-25, XPS 35, С20, НС35
]

STOP_WORDS = {"и", "в", "на", "для", "с", "со", "по", "за", "до", "не", "нужен", "нужно", "нужна", "нужны",
              "купить", "куплю", "надо", "срочно", "пожалуйста", "цена", "цены", "дешево", "дешевле", "район",
              "районе", "доставка", "доставкой", "марка", "марки", "сорт", "мм", "шт", "сомони", "сом"}


# --- Словарь -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProductInfo:
    id: int
    name: str
    category_id: int
    unit: str  # имя единицы (Unit.name)
    grades: tuple  # ((id, имя, canon), ...)
    codes: tuple = ()  # «коды» в названии (а500с, ппр) — canon


@dataclass
class Lexicon:
    products: dict  # id → ProductInfo
    categories: dict  # id → имя
    words: dict  # слово (нормализованное) → {("product"|"category"|"grade", id)}
    districts: dict  # id → имя


@dataclass
class Parsed:
    text: str = ""
    product_ids: list = field(default_factory=list)  # кандидаты (один — товар распознан точно)
    category_id: int | None = None
    grade_id: int | None = None
    grade_label: str = ""
    grade_tokens: list = field(default_factory=list)  # распознанные «марочные» токены (canon)
    quantity: Decimal | None = None
    unit: str | None = None
    budget: Decimal | None = None
    budget_total: bool = False
    district_id: int | None = None
    rest: list = field(default_factory=list)  # нераспознанные слова (для полнотекстового поиска)

    @property
    def unit_price_limit(self) -> Decimal | None:
        """Предел цены за единицу: бюджет за единицу или общий бюджет / количество."""
        if self.budget is None:
            return None
        if self.budget_total:
            if not self.quantity:
                return None
            return (self.budget / self.quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return self.budget

    @property
    def recognized(self) -> bool:
        return bool(self.product_ids or self.category_id or self.grade_id or self.quantity or self.budget
                    or self.district_id)


def _stem_equal(a: str, b: str) -> bool:
    """Одна основа: общее начало ≥ 5 букв (или слово целиком) и разница длин ≤ 3 («кирпича» ~ «кирпич»)."""
    n = min(len(a), len(b))
    if n < 4 or abs(len(a) - len(b)) > 3:
        return False
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common >= min(5, n)


def lookup_word(token: str, lexicon: Lexicon) -> set:
    """Цели слова: точное → общая основа → нечёткое (опечатки «семент», «кирпичь»)."""
    if token in lexicon.words:
        return lexicon.words[token]
    hits = set()
    for word, targets in lexicon.words.items():
        if _stem_equal(token, word):
            hits |= targets
    if hits or len(token) < 5:
        return hits
    best, best_ratio = None, 0.0
    for word in lexicon.words:
        if abs(len(word) - len(token)) > 2:
            continue
        ratio = SequenceMatcher(None, token, word).ratio()
        if ratio > best_ratio:
            best, best_ratio = word, ratio
    return set(lexicon.words[best]) if best and best_ratio >= 0.8 else set()


# --- Разбор ------------------------------------------------------------------------------------------


def _cut(text: str, span) -> str:
    return text[: span[0]] + " " + text[span[1]:]


def parse(query: str, lexicon: Lexicon) -> Parsed:
    text = normalize(query)
    result = Parsed(text=text)

    # 1. Бюджет: «до 12 000 сомони», «не дороже 60 за мешок», «по 60 сомони»
    for m in _BUDGET_RE.finditer(text):
        per_unit = bool(m.group("unitword") or _unit_of(m) or m.group("po"))
        if m.group("po") and not (m.group("cur") or _unit_of(m) or m.group("unitword")):
            continue  # «по 2 штуки» — не бюджет
        if m.group("kw") and not (m.group("cur") or per_unit) and _QTY_RE.match(text, m.start("num")):
            continue  # «до 5 тонн» — это количество, а не бюджет
        result.budget = to_decimal(m.group("num"))
        result.budget_total = not per_unit
        if _unit_of(m) and result.unit is None:
            result.unit = _unit_of(m)
        text = _cut(text, m.span())
        break

    # 2. Марка / сорт (до количества: «М500» и «12 мм» не должны стать количеством)
    for rx in _GRADE_RES:
        for m in list(rx.finditer(text)):
            raw = m.group(0).strip()
            token = canon(raw)
            if re.fullmatch(r"\d+(?:[.,]\d+)?мм", token):
                number = token[:-2].replace(",", ".")
                result.grade_tokens += [f"ø{number}", f"{number.replace('.', ',')}мм"]
            elif re.fullmatch(r"(?:фр|фракци\w*)?\d{1,2}\d{2,3}", token) and "-" in raw:
                a, b = re.findall(r"\d+", raw)[:2]
                result.grade_tokens.append(f"фр{a}{b}")
            else:
                result.grade_tokens.append(token)
        text = rx.sub(" ", text)

    # 3. Количество и единица: «200 мешков», «3 тонны», «5 000 шт», «10 кубов»
    m = _QTY_RE.search(text)
    if m:
        result.quantity = to_decimal(m.group("num"))
        result.unit = _unit_of(m)
        text = _cut(text, m.span())

    # 4. Слова: район, товар, категория
    tokens = [t for t in re.findall(r"[а-яa-z0-9]+", text) if t not in STOP_WORDS and not t.isdigit()]
    product_hits, category_hits, grade_hits, rest = set(), set(), set(), []
    for token in tokens:
        district = next((pk for pk, name in lexicon.districts.items()
                         if _stem_equal(token, normalize(name).split()[0]) or token == normalize(name)), None)
        if district and result.district_id is None:
            result.district_id = district
            continue
        targets = lookup_word(token, lexicon) if len(token) >= 3 else set()
        if not targets:
            code = canon(token)
            targets = {("product", p.id) for p in lexicon.products.values() if code in p.codes}
        if not targets:
            rest.append(token)
            continue
        product_hits |= {pk for kind, pk in targets if kind == "product"}
        category_hits |= {pk for kind, pk in targets if kind == "category"}
        grade_hits |= {pk for kind, pk in targets if kind == "grade"}
    result.rest = rest

    # коды из «марочных» токенов, которые на самом деле часть названия товара (A500C, A240)
    for token in list(result.grade_tokens):
        coded = {p.id for p in lexicon.products.values() if token in p.codes}
        if coded:
            product_hits |= coded
            result.grade_tokens.remove(token)

    _choose(result, lexicon, product_hits, category_hits, grade_hits)
    return result


def _choose(result: Parsed, lexicon: Lexicon, product_hits, category_hits, grade_hits):
    """Товар: кандидаты по словам → сужение по марке и единице. Несколько из одной категории — категория."""
    candidates = set(product_hits)
    if grade_hits:
        candidates |= {pid for pid, p in lexicon.products.items() if any(g[0] in grade_hits for g in p.grades)}
    if category_hits:
        in_categories = {pid for pid, p in lexicon.products.items() if p.category_id in category_hits}
        candidates = (candidates & in_categories) or in_categories if candidates else in_categories
    if not candidates and result.grade_tokens:
        candidates = {pid for pid, p in lexicon.products.items()
                      if any(g[2] in result.grade_tokens for g in p.grades)}
    if not candidates:
        return

    def grade_of(pid):
        p = lexicon.products[pid]
        for gid, name, key in p.grades:
            if gid in grade_hits or key in result.grade_tokens:
                return gid, name
        return None

    if result.grade_tokens or grade_hits:
        with_grade = {pid for pid in candidates if grade_of(pid)}
        candidates = with_grade or candidates
    if result.unit:
        same_unit = {pid for pid in candidates if lexicon.products[pid].unit == result.unit}
        candidates = same_unit or candidates

    result.product_ids = sorted(candidates)
    categories = {lexicon.products[pid].category_id for pid in candidates}
    if len(categories) == 1:
        result.category_id = categories.pop()
    if len(candidates) == 1:
        found = grade_of(result.product_ids[0])
        if found:
            result.grade_id, result.grade_label = found
