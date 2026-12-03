"""
Претензии и возвраты: кто и когда может открыть, фото (без EXIF, приватно), дилер без данных снабженца,
решение и деньги (касса, дебиторка, кредиторка), влияние на trust score, права в панели.
"""

import io
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from freezegun import freeze_time
from PIL import Image

from apps.claims import services
from apps.claims.models import Claim, ClaimStatus, Culprit, Decision
from apps.core.models import PlatformSettings
from apps.finance import debts
from apps.finance import services as cash
from apps.finance.models import CashEntry, EntryKind
from apps.orders import services as orders
from apps.orders.models import OrderStatus, PaymentKind
from apps.ratings import scoring

from .factories import ListingFactory, verified_supplier

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def platform(db):
    s = PlatformSettings.load()
    s.default_markup_percent = D("10")
    s.default_prepayment_percent = D("30")
    s.save()


def _delivered(manager, paid="330"):
    """Доставленный заказ: клиенту 1100 (10 × 110), дилеру 1000; оплачено `paid`."""
    supplier = verified_supplier(first_name="Иван", last_name="Покупателев")
    supplier.supplier_profile.company_name = "ООО Секретный Покупатель"
    supplier.supplier_profile.save()
    order = orders.create_order(supplier, ListingFactory(price=D("100")), quantity=D("10"),
                                delivery_address="Душанбе, ул. Тайная 7")
    orders.take_order(order, manager)
    orders.change_status(order, OrderStatus.CONFIRMED, manager)
    orders.add_payment(order, PaymentKind.PREPAYMENT, D("330"), manager)
    order.refresh_from_db()
    orders.change_status(order, OrderStatus.DELIVERING, manager)
    orders.change_status(order, OrderStatus.DELIVERED, manager)
    if D(paid) > D("330"):
        orders.add_payment(order, PaymentKind.BALANCE, D(paid) - D("330"), manager)
    order.refresh_from_db()
    return order


def _jpeg_with_exif():
    img = Image.new("RGB", (40, 30), "orange")
    exif = Image.Exif()
    exif[0x010F] = "SecretCamera"  # Make
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg")


# --- Открытие ------------------------------------------------------------------------------------


def test_open_claim_rules(manager):
    order = _delivered(manager)
    supplier = order.supplier.user
    assert services.why_cannot_open(supplier, order) == ""
    assert services.why_cannot_open(order.dealer.user, order)  # не покупатель
    with freeze_time(timezone.now() + timedelta(days=15)):
        assert "истёк" in services.why_cannot_open(supplier, order)
    claim = services.open_claim(supplier, order, "shortage", "Не хватает 2 мешков, звоните +992 900 11 22 33")
    assert "***" in claim.description and "900 11" not in claim.description
    assert "уже есть" in services.why_cannot_open(supplier, order)


def test_cannot_open_before_delivery(manager):
    supplier = verified_supplier()
    order = orders.create_order(supplier, ListingFactory(), quantity=D("10"), delivery_address="x")
    assert "после доставки" in services.why_cannot_open(supplier, order)


def test_photos_are_private_and_without_exif(client, manager, dealer):
    order = _delivered(manager)
    client.force_login(order.supplier.user)
    response = client.post(reverse("claims:create", args=[order.pk]),
                           {"kind": "defect", "description": "Половина плитки треснула", "photos": [_jpeg_with_exif()]})
    claim = Claim.objects.get()
    assert response.status_code == 302 and claim.photos.count() == 1
    photo = claim.photos.get()
    url = reverse("claims:photo", args=[photo.pk])
    data = b"".join(client.get(url).streaming_content)
    assert data.startswith(b"\xff\xd8") and b"SecretCamera" not in data
    # дилер заказа видит фото, посторонний дилер и аноним — нет
    client.force_login(order.dealer.user)
    assert client.get(url).status_code == 200
    client.force_login(dealer)
    assert client.get(url).status_code == 404
    client.logout()
    assert client.get(url).status_code == 404
    # на диске — зашифровано
    assert not photo.image.storage.read_raw(photo.image.name).startswith(b"\xff\xd8")


def test_too_many_photos(client, manager):
    order = _delivered(manager)
    client.force_login(order.supplier.user)
    files = [_jpeg_with_exif() for _ in range(11)]
    client.post(reverse("claims:create", args=[order.pk]), {"kind": "defect", "description": "много фото тут",
                                                            "photos": files})
    assert not Claim.objects.exists()


def test_dealer_sees_claim_without_supplier_data(client, manager):
    order = _delivered(manager)
    claim = services.open_claim(order.supplier.user, order, "defect", "Брак в партии, трещины")
    client.force_login(order.dealer.user)
    html = client.get(reverse("claims:dealer_detail", args=[claim.pk])).content.decode()
    assert "Брак в партии" in html
    for secret in ("Секретный", "Покупателев", order.supplier.user.email, "Тайная"):
        assert secret not in html
    client.post(reverse("claims:dealer_detail", args=[claim.pk]), {"text": "Отгрузили целым, есть фото +992900112233"})
    claim.refresh_from_db()
    assert claim.dealer_explanation.startswith("Отгрузили") and "900112233" not in claim.dealer_explanation


def test_foreign_dealer_and_supplier_get_404(client, manager, dealer, supplier):
    order = _delivered(manager)
    claim = services.open_claim(order.supplier.user, order, "defect", "Брак в партии, трещины")
    client.force_login(dealer)
    assert client.get(reverse("claims:dealer_detail", args=[claim.pk])).status_code == 404
    client.force_login(supplier)
    assert client.get(reverse("claims:detail", args=[claim.pk])).status_code == 404


# --- Решение и деньги -----------------------------------------------------------------------------


def test_partial_refund_without_cash_reduces_debt(manager):
    order = _delivered(manager)  # оплачено 330 из 1100
    claim = services.open_claim(order.supplier.user, order, "shortage", "Не хватает 2 мешков")
    services.take_claim(claim, manager)
    claim = services.resolve(claim, manager, decision=Decision.PARTIAL_REFUND, culprit=Culprit.DELIVERY,
                             comment="Уменьшаем сумму на 2 мешка", amount=D("220"))
    order.refresh_from_db()
    assert claim.status == ClaimStatus.RESOLVED and claim.cash_refund == D("0")
    assert order.client_total == D("880") and order.client_due == D("550")  # дебиторка уменьшилась
    assert order.dealer_total == D("1000")  # вина доставки — дилеру платим полностью
    assert not CashEntry.objects.filter(kind=EntryKind.REFUND).exists()
    [row] = debts.receivables(manager)
    assert row.due == D("550")


def test_full_refund_dealer_fault_creates_cash_refund_and_reduces_payable(manager):
    order = _delivered(manager, paid="1100")
    orders.add_payment(order, PaymentKind.DEALER, D("400"), manager)
    claim = services.open_claim(order.supplier.user, order, "wrong_grade", "Привезли М400 вместо М500")
    before = cash.balance(manager)
    claim = services.resolve(claim, manager, decision=Decision.FULL_REFUND, culprit=Culprit.DEALER,
                             comment="Товар забран, деньги вернули")
    order.refresh_from_db()
    assert claim.refund_amount == D("1100") and claim.cash_refund == D("1100")
    assert claim.refund_payment.kind == PaymentKind.REFUND
    assert cash.balance(manager) == before - D("1100")
    assert CashEntry.objects.get(kind=EntryKind.REFUND).amount == D("-1100")
    assert order.client_due == D("0") and order.dealer_total == D("0")
    assert order.dealer_overpaid == D("400")  # дилер должен вернуть выплаченное
    assert debts.payables(manager) == []


def test_partial_refund_dealer_fault_deducts_by_dealer_price(manager):
    order = _delivered(manager, paid="1100")
    claim = services.open_claim(order.supplier.user, order, "defect", "Два мешка порваны")
    claim = services.resolve(claim, manager, decision=Decision.PARTIAL_REFUND, culprit=Culprit.DEALER,
                             comment="Возврат за 2 мешка", amount=D("220"))
    order.refresh_from_db()
    assert claim.dealer_deduction == D("200.00")  # 220 × 100 / 110
    assert claim.cash_refund == D("220") and order.dealer_total == D("800")


def test_refusal_and_replacement_move_no_money(manager):
    order = _delivered(manager)
    claim = services.open_claim(order.supplier.user, order, "other", "Не понравился цвет")
    claim = services.resolve(claim, manager, decision=Decision.REFUSAL, culprit=Culprit.CLIENT,
                             comment="Товар соответствует заказу")
    order.refresh_from_db()
    assert claim.status == ClaimStatus.REJECTED and order.client_credit == D("0")
    claim2 = services.open_claim(order.supplier.user, order, "defect", "Треснули блоки при разгрузке")
    claim2 = services.resolve(claim2, manager, decision=Decision.REPLACEMENT, culprit=Culprit.DEALER,
                              comment="Дилер заменит 3 блока")
    assert claim2.status == ClaimStatus.RESOLVED and claim2.dealer_deduction == D("0")


def test_resolve_validation(manager):
    order = _delivered(manager)
    claim = services.open_claim(order.supplier.user, order, "defect", "Брак в партии, трещины")
    with pytest.raises(services.ClaimError):
        services.resolve(claim, manager, decision=Decision.PARTIAL_REFUND, culprit=Culprit.DEALER, comment="x",
                         amount=D("5000"))
    with pytest.raises(services.ClaimError):
        services.resolve(claim, manager, decision=Decision.REFUSAL, culprit=Culprit.CLIENT, comment=" ")
    services.resolve(claim, manager, decision=Decision.REFUSAL, culprit=Culprit.CLIENT, comment="нет")
    with pytest.raises(services.ClaimError):
        services.resolve(claim, manager, decision=Decision.REFUSAL, culprit=Culprit.CLIENT, comment="ещё раз")


def test_dealer_fault_lowers_trust_score(manager):
    order = _delivered(manager, paid="1100")
    before = scoring.compute(order.dealer).trust_score
    claim = services.open_claim(order.supplier.user, order, "defect", "Брак в партии, трещины")
    services.resolve(claim, manager, decision=Decision.REPLACEMENT, culprit=Culprit.DEALER, comment="замена")
    after = scoring.compute(order.dealer)
    assert after.trust_score < before
    assert any("Претензии по вине дилера" in k for k in after.penalties)


# --- Панель ---------------------------------------------------------------------------------------


def test_panel_flow_and_rights(client, manager, moderator):
    order = _delivered(manager)
    claim = services.open_claim(order.supplier.user, order, "shortage", "Не хватает 2 мешков")
    client.force_login(manager)
    assert client.get(reverse("panel:claims")).status_code == 200
    html = client.get(reverse("panel:claim_detail", args=[claim.pk])).content.decode()
    assert "Секретный Покупатель" in html  # команде — контакты видны
    client.post(reverse("panel:claim_take", args=[claim.pk]))
    response = client.post(reverse("panel:claim_resolve", args=[claim.pk]), {
        "decision": "partial_refund", "culprit": "unknown", "amount": "100", "comment": "Компенсация"})
    assert response.status_code == 302
    claim.refresh_from_db()
    assert claim.status == ClaimStatus.RESOLVED and claim.manager == manager
    client.force_login(moderator)
    assert client.get(reverse("panel:claims")).status_code == 403


def test_order_page_shows_claim_button(client, manager):
    order = _delivered(manager)
    client.force_login(order.supplier.user)
    html = client.get(reverse("orders:detail", args=[order.pk])).content.decode()
    assert reverse("claims:create", args=[order.pk]) in html


def test_claims_in_profit_and_loss(manager):
    from apps.finance import reports

    order = _delivered(manager, paid="1100")
    claim = services.open_claim(order.supplier.user, order, "defect", "Два мешка порваны")
    services.resolve(claim, manager, decision=Decision.PARTIAL_REFUND, culprit=Culprit.DEALER,
                     comment="Возврат за 2 мешка", amount=D("220"))
    today = timezone.localdate()
    pnl = reports.profit_and_loss(today, today)
    # наценка 100 − возврат 220 + удержание с дилера 200 = 80
    assert (pnl.margin, pnl.claim_refunds, pnl.claim_deductions, pnl.profit) == (D("100"), D("220"), D("200"), D("80"))
