"""
Акты сверки взаиморасчётов за период — с клиентом (снабженцем) и с дилером. Выгрузка в Excel и PDF.

Клиент: дебет — отгрузка по заказу (наша цена × кол-во + доставка, дата первого перехода «В доставке»),
возврат клиенту; кредит — оплаты клиента. Сальдо > 0 — клиент должен нам, < 0 — аванс клиента.
Дилер: кредит — отгрузка (цена дилера × кол-во), дебет — наши выплаты. Сальдо > 0 — мы должны дилеру.

Конфиденциальность: в акте клиента нет дилера и его цены, в акте дилера — клиента, адреса и нашей цены.
Менеджер строит акт только по своим заказам (`debts.scoped_orders`). Отменённые заказы не начисляются.
"""

import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils.translation import gettext as _

from apps.orders.models import CLIENT_IN_KINDS, OrderStatus, Payment, PaymentKind

from .debts import scoped_orders, status_dates

ZERO = Decimal("0.00")


@dataclass
class ActLine:
    day: date
    text: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO


@dataclass
class Act:
    party: str  # "client" | "dealer"
    name: str
    date_from: date
    date_to: date
    opening: Decimal = ZERO  # сальдо на начало
    lines: list[ActLine] = field(default_factory=list)

    @property
    def debit_total(self) -> Decimal:
        return sum((x.debit for x in self.lines), ZERO)

    @property
    def credit_total(self) -> Decimal:
        return sum((x.credit for x in self.lines), ZERO)

    @property
    def closing(self) -> Decimal:
        return self.opening + self._delta(self.debit_total, self.credit_total)

    def _delta(self, debit, credit):
        # клиент: долг растёт дебетом; дилер: наш долг растёт кредитом
        return debit - credit if self.party == "client" else credit - debit

    @property
    def closing_text(self) -> str:
        c = self.closing
        if self.party == "client":
            if c > 0:
                return _("Задолженность клиента перед OyandaSoz: %(s)s сом.") % {"s": c}
            if c < 0:
                return _("Аванс клиента (наш долг): %(s)s сом.") % {"s": -c}
        else:
            if c > 0:
                return _("Задолженность OyandaSoz перед дилером: %(s)s сом.") % {"s": c}
            if c < 0:
                return _("Переплата дилеру: %(s)s сом.") % {"s": -c}
        return _("Взаиморасчёты закрыты, задолженности нет.")


def _events(party, orders):
    """Все события (дата, текст, дебет, кредит) по заказам контрагента."""
    orders = list(orders)
    shipped = status_dates([o.pk for o in orders], OrderStatus.DELIVERING)
    events = []
    for order in orders:
        if order.pk in shipped and order.status != OrderStatus.CANCELLED:
            if party == "client":
                events.append(ActLine(shipped[order.pk], _("Отгрузка, заказ %(n)s: %(t)s") % {
                    "n": order.number, "t": order.title}, debit=order.client_total))
            else:
                events.append(ActLine(shipped[order.pk], _("Отгрузка, заказ %(n)s: %(t)s") % {
                    "n": order.number, "t": order.title}, credit=order.dealer_total))
    kinds = [*CLIENT_IN_KINDS, PaymentKind.REFUND] if party == "client" else [PaymentKind.DEALER]
    for p in Payment.objects.filter(order__in=orders, kind__in=kinds).select_related("order"):
        text = _("%(k)s, заказ %(n)s") % {"k": p.get_kind_display(), "n": p.order.number}
        if p.is_reversal:
            text = _("Сторно: %(t)s") % {"t": text}
        if p.kind in CLIENT_IN_KINDS:
            events.append(ActLine(p.paid_at, text, credit=p.amount))
        else:  # возврат клиенту или выплата дилеру — дебет
            events.append(ActLine(p.paid_at, text, debit=p.amount))
    events.sort(key=lambda e: e.day)
    return events


def build_act(party: str, profile, date_from: date, date_to: date, user) -> Act:
    orders = scoped_orders(user)
    if party == "client":
        orders = orders.filter(supplier=profile)
        name = profile.company_name or profile.user.get_full_name() or profile.user.email
    else:
        orders = orders.filter(dealer=profile)
        name = str(profile)
    act = Act(party=party, name=name, date_from=date_from, date_to=date_to)
    for event in _events(party, orders):
        if event.day < date_from:
            act.opening += act._delta(event.debit, event.credit)
        elif event.day <= date_to:
            act.lines.append(event)
    return act


# --- Выгрузки ---------------------------------------------------------------------------------------

TITLE = "Акт сверки взаиморасчётов"


def _header(act):
    who = _("клиент") if act.party == "client" else _("дилер")
    return [
        TITLE,
        _("между OyandaSoz и %(who)s «%(name)s»") % {"who": who, "name": act.name},
        _("за период с %(a)s по %(b)s") % {"a": act.date_from.strftime("%d.%m.%Y"), "b": act.date_to.strftime("%d.%m.%Y")},
    ]


def build_xlsx(act: Act) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Акт сверки"
    for line in _header(act):
        ws.append([line])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    ws.append([_("Сальдо на начало"), "", float(act.opening)])
    ws.append([_("Дата"), _("Операция"), _("Дебет"), _("Кредит")])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    for x in act.lines:
        ws.append([x.day, x.text, float(x.debit) if x.debit else None, float(x.credit) if x.credit else None])
        ws.cell(row=ws.max_row, column=1).number_format = "DD.MM.YYYY"
    ws.append([_("Обороты за период"), "", float(act.debit_total), float(act.credit_total)])
    ws.append([_("Сальдо на конец"), "", float(act.closing)])
    ws.append([act.closing_text])
    for col, width in zip("ABCD", (14, 60, 16, 16)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_col=3, max_col=4):
        for cell in row:
            if isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


FONT_DIRS = [Path("/usr/share/fonts/truetype/dejavu"), Path(settings.BASE_DIR) / "static" / "fonts"]


def _register_fonts() -> tuple[str, str]:
    """DejaVu (кириллица). Нет шрифта — Helvetica (PDF без кириллицы, только для разработки без Docker)."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if "DejaVu" in pdfmetrics.getRegisteredFontNames():
        return "DejaVu", "DejaVu-Bold"
    for folder in FONT_DIRS:
        regular, bold = folder / "DejaVuSans.ttf", folder / "DejaVuSans-Bold.ttf"
        if regular.exists():
            pdfmetrics.registerFont(TTFont("DejaVu", str(regular)))
            pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(bold if bold.exists() else regular)))
            return "DejaVu", "DejaVu-Bold"
    return "Helvetica", "Helvetica-Bold"


def _money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") if value else ""


def build_pdf(act: Act) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = _register_fonts()
    text = ParagraphStyle("t", fontName=regular, fontSize=9, leading=12)
    title = ParagraphStyle("h", fontName=bold, fontSize=13, leading=16, spaceAfter=4)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=15 * mm, title=TITLE)
    head = _header(act)
    # Paragraph разбирает разметку — данные экранируем
    story = [Paragraph(escape(head[0]), title), Paragraph(escape(head[1]), text), Paragraph(escape(head[2]), text),
             Spacer(1, 6 * mm)]
    rows = [[_("Дата"), _("Операция"), _("Дебет"), _("Кредит")],
            ["", _("Сальдо на начало"), _money(act.opening) or "0,00", ""]]
    for x in act.lines:
        rows.append([x.day.strftime("%d.%m.%Y"), Paragraph(escape(x.text), text), _money(x.debit), _money(x.credit)])
    rows.append(["", _("Обороты за период"), _money(act.debit_total) or "0,00", _money(act.credit_total) or "0,00"])
    rows.append(["", _("Сальдо на конец"), _money(act.closing) or "0,00", ""])
    table = Table(rows, colWidths=[22 * mm, 100 * mm, 29 * mm, 29 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), regular, 9),
        ("FONT", (0, 0), (-1, 0), bold, 9),
        ("FONT", (0, -2), (-1, -1), bold, 9),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#A8A59E")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3E9D2")),
    ]))
    story += [table, Spacer(1, 6 * mm), Paragraph(escape(act.closing_text), ParagraphStyle("b", parent=text, fontName=bold)),
              Spacer(1, 14 * mm),
              Paragraph(_("От OyandaSoz: ____________________        От контрагента: ____________________"), text)]
    doc.build(story)
    return buf.getvalue()
