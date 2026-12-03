"""Перенос уже записанных платежей в кассы сотрудников (кто записал — у того и деньги)."""

from django.db import migrations

SIGN = {"prepayment": 1, "balance": 1, "refund": -1, "dealer": -1}
KIND = {"prepayment": "client_in", "balance": "client_in", "refund": "refund", "dealer": "dealer"}


def forwards(apps, schema_editor):
    Payment = apps.get_model("orders", "Payment")
    CashEntry = apps.get_model("finance", "CashEntry")
    entries = []
    for p in Payment.objects.filter(created_by__isnull=False, cash_entry__isnull=True).order_by("pk"):
        entries.append(CashEntry(
            holder_id=p.created_by_id, kind=KIND[p.kind], amount=p.amount * SIGN[p.kind], entry_date=p.paid_at,
            order_id=p.order_id, payment_id=p.pk, note=p.note, created_by_id=p.created_by_id,
        ))
    CashEntry.objects.bulk_create(entries)


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0001_initial"),
        ("orders", "0005_payment_idempotency_key_payment_reverses_and_more"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
