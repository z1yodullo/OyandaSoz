"""
Строительные калькуляторы: формулы (без БД, на стартовых нормах), нормы из БД, перевод в единицы
справочника, стоимость только по НАШЕЙ цене, черновик заявки, права в панели.
"""

from decimal import Decimal

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.audit.models import AuditAction, AuditLog
from apps.calculators import formulas as f
from apps.calculators.models import CalcMaterial, Calculator, Norm
from apps.calculators.registry import BY_SLUG, CALCULATORS
from apps.calculators.services import DISCLAIMER, calculate, sync_calculators
from apps.catalog.models import Grade, Product
from apps.core.models import PlatformSettings
from apps.procurement.models import BudgetType, Demand, DemandDraftItem
from tests.factories import ListingFactory, SupplierFactory, make_verified, verified_dealer_profile

D = Decimal


def norms(slug):
    return {n.key: n.value for n in BY_SLUG[slug].norms}


WALLS = {"wall_length": D("10"), "wall_height": D("3"), "windows_count": 0, "doors_count": 0}


# --- Формулы -------------------------------------------------------------------------------------


def test_helpers():
    assert f.with_reserve(D("100"), D("10")) == D("110.000")
    assert f.ceil_to(D("10.01"), D("1")) == D("11")
    assert f.ceil_to(D("1.71"), D("0.1")) == D("1.8")
    assert f.ceil_to(D("2"), D("1")) == D("2")


def test_openings_are_subtracted():
    data = {**WALLS, "windows_count": 1, "window_width": D("1.2"), "window_height": D("1.4"),
            "doors_count": 1, "door_width": D("0.9"), "door_height": D("2.1")}
    assert f.net_wall_area(data) == D("26.43")


def test_openings_larger_than_wall_is_error():
    data = {**WALLS, "windows_count": 20, "window_width": D("2"), "window_height": D("2")}
    with pytest.raises(f.CalcError):
        f.net_wall_area(data)


def test_brick_formula():
    data = {**WALLS, "windows_count": 1, "window_width": D("1.2"), "window_height": D("1.4"),
            "doors_count": 1, "door_width": D("0.9"), "door_height": D("2.1"),
            "brick_type": "single", "thickness": "one"}
    lines = {line.code: line for line in f.brick(data, norms("brick"), D("5")).lines}
    assert lines["brick"].amount == D("2830.653")  # 26.43 м² × 102 шт × 1.05
    # раствор: 26.43 × 0.25 × 0.23 = 1.519725 м³ → цемент ×320 ×1.05, песок ×1.1 ×1.05
    assert lines["cement"].amount == D("510.628")
    assert lines["sand"].amount == D("1.755")


def test_brick_type_and_thickness_change_norm():
    base = {**WALLS, "reserve": D("0")}
    one = f.brick({**base, "brick_type": "single", "thickness": "one"}, norms("brick"), D("0")).lines[0].amount
    two = f.brick({**base, "brick_type": "single", "thickness": "two"}, norms("brick"), D("0")).lines[0].amount
    double = f.brick({**base, "brick_type": "double", "thickness": "one"}, norms("brick"), D("0")).lines[0].amount
    assert (one, two, double) == (D("3060"), D("6120"), D("1560"))


def test_gasblock_formula():
    data = {**WALLS, "thickness_mm": 300, "block_height_mm": 200}
    lines = {line.code: line for line in f.gasblock(data, norms("gasblock"), D("5")).lines}
    assert lines["block"].amount == D("9.450")  # 30 м² × 0.3 м × 1.05
    assert "263 шт" in lines["block"].note  # 30 / (0.6 × 0.2) = 250 × 1.05 → 263
    assert lines["block_glue"].amount == D("236.250")  # 9 м³ × 25 кг × 1.05


def test_concrete_formula_by_grade():
    result = f.concrete({"volume": D("2"), "grade": "m200"}, norms("concrete"), D("0"))
    lines = {line.code: line for line in result.lines}
    assert lines["cement"].amount == D("580.000")
    assert lines["sand"].amount == D("1.240")
    assert lines["gravel"].amount == D("1.660")
    ready = lines["ready_concrete"]
    assert ready.optional and ready.grade_hint == "М200" and ready.amount == D("2.000")
    m400 = {line.code: line for line in f.concrete({"volume": D("2"), "grade": "m400"}, norms("concrete"), D("0")).lines}
    assert m400["cement"].amount == D("960.000")


def test_concrete_volume_from_dimensions():
    by_dims = f.concrete({"length": D("2"), "width": D("1"), "height": D("0.5"), "grade": "m200"},
                         norms("concrete"), D("0"))
    assert by_dims.info[0][1] == D("1.000")
    with pytest.raises(f.CalcError):
        f.concrete({"length": D("2"), "grade": "m200"}, norms("concrete"), D("0"))


def test_mortar_formula():
    lines = f.mortar({"volume": D("1"), "proportion": "p4"}, norms("mortar"), D("0")).lines
    assert [line.amount for line in lines] == [D("360.000"), D("1.100")]


def test_plaster_formula():
    gypsum = f.plaster({**WALLS, "thickness_mm": D("10"), "kind": "gypsum"}, norms("plaster"), D("0")).lines[0]
    cement = f.plaster({**WALLS, "thickness_mm": D("10"), "kind": "cement"}, norms("plaster"), D("0")).lines[0]
    assert (gypsum.code, gypsum.amount) == ("plaster_gypsum", D("270.000"))
    assert (cement.code, cement.amount) == ("plaster_cement", D("510.000"))


def test_tile_glue_formula():
    line = f.tile_glue({"area": D("10"), "tile_size": "s30_40"}, norms("tile-glue"), D("0")).lines[0]
    assert line.amount == D("42.000")


def test_screed_formula():
    lines = f.screed({"area": D("20"), "thickness_mm": D("50"), "kind": "cement_sand"}, norms("screed"), D("0")).lines
    assert [line.amount for line in lines] == [D("400.000"), D("1.100")]
    mix = f.screed({"area": D("20"), "thickness_mm": D("50"), "kind": "mix"}, norms("screed"), D("0")).lines
    assert mix[0].code == "screed_mix" and mix[0].amount == D("1800.000")


def test_insulation_formula():
    line = f.insulation({"area": D("100"), "thickness_mm": D("50"), "kind": "wool"}, norms("insulation"), D("0")).lines[0]
    assert line.amount == D("5.000") and "17 упаковок" in line.note


def test_roofing_formula_uses_angle():
    data = {"length": D("10"), "span": D("4"), "angle": D("60"), "slopes": 2, "material": "profnastil"}
    result = f.roofing(data, norms("roofing"), D("0"))
    assert result.info[0][1] == D("160.000")  # ширина по уклону 4 / cos 60° = 8
    assert result.lines[0].amount == D("184.000")  # × 1.15 нахлёст
    flat = f.roofing({**data, "angle": D("0")}, norms("roofing"), D("0"))
    assert flat.info[0][1] == D("80.000")
    slate = f.roofing({**data, "material": "slate"}, norms("roofing"), D("0")).lines[0]
    assert (slate.unit, slate.amount) == ("лист", D("100.000"))


def test_drywall_formula():
    lines = {l.code: l.amount for l in f.drywall({"area": D("30"), "surface": "wall", "layers": 1},
                                                 norms("drywall"), D("0")).lines}
    assert lines == {"drywall": D("10.000"), "profile_main": D("60.000"), "profile_guide": D("21.000"),
                     "screws": D("900.000")}
    two = {l.code: l.amount for l in f.drywall({"area": D("30"), "surface": "wall", "layers": 2},
                                               norms("drywall"), D("0")).lines}
    assert two["drywall"] == D("20.000") and two["screws"] == D("1800.000")


def test_paint_formula():
    line = f.paint({**WALLS, "layers": 2, "kind": "interior"}, norms("paint"), D("0")).lines[0]
    assert line.amount == D("7.200")


def test_every_calculator_has_norms_for_its_formula():
    """Каждая норма, которую читает формула, есть в стартовых нормах (иначе KeyError на сайте)."""
    keys = {spec.slug: {n.key for n in spec.norms} for spec in CALCULATORS}
    assert len(CALCULATORS) == 11
    for spec in CALCULATORS:
        assert keys[spec.slug], spec.slug
        assert {m.code for m in spec.materials}, spec.slug


# --- БД: нормы, справочник, цены -----------------------------------------------------------------


@pytest.fixture
def calc_db(db):
    call_command("loaddata", "catalog_initial", verbosity=0)
    sync_calculators()
    return Calculator.objects.get


def test_sync_is_idempotent_and_keeps_moderator_edits(calc_db):
    norm = Norm.objects.get(calculator__slug="brick", key="bricks_per_m2_single_one")
    norm.value = D("110")
    norm.save()
    assert sync_calculators() == 0
    norm.refresh_from_db()
    assert norm.value == D("110")
    assert Calculator.objects.count() == 11


def test_materials_linked_to_catalog_by_name(calc_db):
    cement = CalcMaterial.objects.get(calculator__slug="brick", code="cement")
    assert cement.product.name == "Цемент (мешок 50 кг)" and cement.grade.name.startswith("М400")
    assert CalcMaterial.objects.get(calculator__slug="drywall", code="drywall").product is None


def test_calculation_uses_norm_from_db(calc_db, supplier):
    calculator = calc_db(slug="brick")
    data = {**WALLS, "brick_type": "single", "thickness": "one", "reserve": D("0")}
    assert calculate(calculator, data, supplier).rows[0].quantity == D("3060")
    Norm.objects.filter(calculator=calculator, key="bricks_per_m2_single_one").update(value=D("100"))
    assert calculate(calculator, data, supplier).rows[0].quantity == D("3000")


def test_conversion_to_catalog_units(calc_db, supplier):
    data = {**WALLS, "brick_type": "single", "thickness": "one", "reserve": D("5")}
    rows = {r.code: r for r in calculate(calc_db(slug="brick"), data, supplier).rows}
    assert (rows["brick"].quantity, rows["brick"].unit) == (D("3213"), "шт")  # 3060 × 1.05
    # цемент: 7.5 м³ кладки × 0.23 × 320 × 1.05 = 579.6 кг → 12 мешков по 50 кг
    assert (rows["cement"].quantity, rows["cement"].unit) == (D("12"), "мешок")
    assert rows["sand"].unit == "м³" and rows["sand"].quantity == D("2")  # 1.99 → вверх до 0.1


def test_concrete_grade_hint_picks_catalog_grade(calc_db, supplier):
    calculator = calc_db(slug="concrete")
    rows = {r.code: r for r in calculate(calculator, {"volume": D("1"), "grade": "m200", "reserve": D("0")},
                                         supplier).rows}
    assert rows["ready_concrete"].grade.name.startswith("М200")
    # М100 готового бетона в справочнике нет — «любую марку» не подставляем
    rows = {r.code: r for r in calculate(calculator, {"volume": D("1"), "grade": "m100", "reserve": D("0")},
                                         supplier).rows}
    assert not rows["ready_concrete"].linked


@pytest.fixture
def cement_listing(calc_db):
    settings = PlatformSettings.load()
    settings.default_markup_percent = D("10")
    settings.save()
    product = Product.objects.get(name="Цемент (мешок 50 кг)")
    dealer = verified_dealer_profile()
    dealer.company_name = "ООО Секретный Дилер"
    dealer.save()
    return ListingFactory(dealer=dealer, product=product, grade=product.grades.get(name__startswith="М400"),
                          price=D("77.00"))


def _mortar_url(**extra):
    params = {"volume": "1", "proportion": "p4", "reserve": "0", **extra}
    return reverse("calculators:detail", args=["mortar"]) + "?" + "&".join(f"{k}={v}" for k, v in params.items())


def test_price_is_ours_and_dealer_data_hidden(client, supplier, cement_listing):
    client.force_login(supplier)
    html = client.get(_mortar_url()).content.decode()
    # 360 кг → 8 мешков × НАША цена 84,70 (77 + 10%)
    assert "84,70" in html and "677,60" in html
    assert "77,00" not in html and "77 сом" not in html
    assert "Секретный" not in html
    assert DISCLAIMER in html


def test_anonymous_sees_prices_and_login_link(client, cement_listing):
    html = client.get(_mortar_url()).content.decode()
    assert "84,70" in html and "Войдите, чтобы добавить в заявку" in html


def test_dealer_sees_quantities_without_prices(client, cement_listing):
    dealer_user = cement_listing.dealer.user
    client.force_login(dealer_user)
    response = client.get(_mortar_url())
    html = response.content.decode()
    assert response.status_code == 200 and "8 мешок" in html
    assert "84,70" not in html and "77,00" not in html and "Добавить в заявку" not in html
    url = reverse("calculators:to_draft", args=["mortar"])
    assert client.post(url, {"volume": "1", "proportion": "p4", "reserve": "0", "line": "cement"}).status_code == 403


def test_garbage_input_is_form_error(client, calc_db):
    for params in ({"volume": "abc"}, {"volume": "-5"}, {"volume": "1e30"}, {"proportion": "zzz"}):
        response = client.get(_mortar_url(**params))
        assert response.status_code == 200
        assert "Результат" not in response.content.decode()
    response = client.get(reverse("calculators:detail", args=["brick"]) +
                          "?wall_length=2&wall_height=1&windows_count=5&window_width=1&window_height=1"
                          "&brick_type=single&thickness=one&reserve=5")
    assert "Окна и двери занимают" in response.content.decode()


def test_list_and_htmx_result(client, calc_db):
    html = client.get(reverse("calculators:list")).content.decode()
    for spec in CALCULATORS:
        assert reverse("calculators:detail", args=[spec.slug]) in html
    response = client.get(_mortar_url(), HTTP_HX_REQUEST="true")
    assert "<html" not in response.content.decode() and "Результат" in response.content.decode()


def test_inactive_calculator_is_404(client, calc_db):
    Calculator.objects.filter(slug="mortar").update(is_active=False)
    assert client.get(_mortar_url()).status_code == 404


# --- Черновик заявки -----------------------------------------------------------------------------


def _to_draft(client, **extra):
    data = {"volume": "1", "proportion": "p4", "reserve": "0", "line": ["cement", "sand"], **extra}
    return client.post(reverse("calculators:to_draft", args=["mortar"]), data)


def test_add_to_draft_recalculates_on_server(client, supplier, calc_db):
    client.force_login(supplier)
    # подставленное «количество» клиента игнорируется — считаем сами
    response = _to_draft(client, quantity="99999")
    assert response.status_code == 302 and response["Location"] == reverse("procurement:draft")
    items = {i.product.name: i for i in DemandDraftItem.objects.all()}
    assert items["Цемент (мешок 50 кг)"].quantity == D("8")
    assert items["Песок речной"].quantity == D("1.1")
    assert items["Цемент (мешок 50 кг)"].source == "Кладочный раствор"
    _to_draft(client)  # повтор — количество складывается, а не дублируется строка
    assert DemandDraftItem.objects.count() == 2
    assert DemandDraftItem.objects.get(product__name="Цемент (мешок 50 кг)").quantity == D("16")


def test_anonymous_add_to_draft_goes_to_login(client, calc_db):
    response = _to_draft(client)
    assert response.status_code == 302 and "login" in response["Location"]


def test_unverified_supplier_cannot_submit(client, supplier, calc_db):
    client.force_login(supplier)
    _to_draft(client)
    items = list(DemandDraftItem.objects.all())
    data = {"action": "submit", **{f"qty_{i.pk}": str(i.quantity) for i in items}}
    response = client.post(reverse("procurement:draft"), data)
    assert response.status_code == 302 and "verification" in response["Location"]
    assert not Demand.objects.exists() and DemandDraftItem.objects.count() == 2


def test_verified_supplier_submits_draft_as_separate_demands(client, supplier, calc_db, django_capture_on_commit_callbacks):
    make_verified(supplier)
    client.force_login(supplier)
    _to_draft(client)
    cement, sand = DemandDraftItem.objects.order_by("pk")
    data = {"action": "submit", f"qty_{cement.pk}": "10", f"budget_{cement.pk}": "900",
            f"qty_{sand.pk}": "1.1", "comment": "Звоните +992 900 00 00 00"}
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("procurement:draft"), data)
    assert response.status_code == 302
    demands = {d.product.name: d for d in Demand.objects.all()}
    assert len(demands) == 2
    assert demands["Цемент (мешок 50 кг)"].quantity == D("10")
    assert demands["Цемент (мешок 50 кг)"].budget == D("900")
    assert demands["Цемент (мешок 50 кг)"].budget_type == BudgetType.TOTAL
    assert demands["Песок речной"].budget is None
    assert not DemandDraftItem.objects.exists()


def test_draft_remove_and_foreign_item(client, supplier, calc_db):
    client.force_login(supplier)
    _to_draft(client)
    item = DemandDraftItem.objects.first()
    client.post(reverse("procurement:draft"), {"action": f"remove:{item.pk}"})
    assert not DemandDraftItem.objects.filter(pk=item.pk).exists()
    other = make_verified(SupplierFactory())
    client.force_login(other)
    remaining = DemandDraftItem.objects.get()
    client.post(reverse("procurement:draft"), {"action": f"remove:{remaining.pk}"})
    assert DemandDraftItem.objects.filter(pk=remaining.pk).exists()  # чужую позицию не удалить


def test_dealer_and_staff_have_no_draft(client, dealer, manager):
    for user in (dealer, manager):
        client.force_login(user)
        assert client.get(reverse("procurement:draft")).status_code == 403


# --- Панель --------------------------------------------------------------------------------------


def test_panel_moderator_edits_norm_with_audit(client, moderator, calc_db):
    calculator = calc_db(slug="mortar")
    client.force_login(moderator)
    url = reverse("panel:calculator_edit", args=[calculator.pk])
    assert client.get(url).status_code == 200
    data = {"name": calculator.name, "description": calculator.description, "reserve_percent": "7",
            "is_active": "on"}
    for norm in calculator.norms.all():
        data[f"norm_{norm.pk}"] = "400" if norm.key == "cement_kg_p4" else str(norm.value)
    for m in calculator.materials.all():
        data[f"pos_{m.pk}"] = f"g:{m.grade_id}" if m.grade_id else (f"p:{m.product_id}" if m.product_id else "")
        data[f"pack_{m.pk}"] = str(m.pack_size)
        data[f"step_{m.pk}"] = str(m.step)
    response = client.post(url, data)
    assert response.status_code == 302
    assert Norm.objects.get(calculator=calculator, key="cement_kg_p4").value == D("400")
    calculator.refresh_from_db()
    assert calculator.reserve_percent == D("7")
    log = AuditLog.objects.get(action=AuditAction.SETTINGS_CHANGED, object_id=str(calculator.pk))
    assert log.details["changes"]["cement_kg_p4"] == ["360.0000", "400"]


def test_panel_moderator_links_material(client, moderator, calc_db):
    calculator = calc_db(slug="drywall")
    material = calculator.materials.get(code="drywall")
    product = Product.objects.get(name="Фанера")
    grade = Grade.objects.filter(product=product).first()
    client.force_login(moderator)
    data = {"name": calculator.name, "reserve_percent": "10", "is_active": "on"}
    for norm in calculator.norms.all():
        data[f"norm_{norm.pk}"] = str(norm.value)
    for m in calculator.materials.all():
        data[f"pos_{m.pk}"] = f"g:{grade.pk}" if m.pk == material.pk else ""
        data[f"pack_{m.pk}"] = str(m.pack_size)
        data[f"step_{m.pk}"] = str(m.step)
    client.post(reverse("panel:calculator_edit", args=[calculator.pk]), data)
    material.refresh_from_db()
    assert (material.product, material.grade) == (product, grade)


def test_panel_manager_read_only_and_clients_404(client, manager, supplier, calc_db):
    calculator = calc_db(slug="mortar")
    url = reverse("panel:calculator_edit", args=[calculator.pk])
    client.force_login(manager)
    assert client.get(reverse("panel:calculators")).status_code == 200
    html = client.get(url).content.decode()
    assert "disabled" in html and "Только просмотр" in html
    assert client.post(url, {"name": "x"}).status_code == 403
    client.force_login(supplier)
    assert client.get(url).status_code == 404
