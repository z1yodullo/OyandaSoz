"""
Индексы для поиска в панели и каталоге по подстроке (icontains → UPPER(col) LIKE UPPER('%…%')).

Обычный B-tree для LIKE '%…%' бесполезен; триграммный GIN (pg_trgm) ускоряет такие запросы на больших
таблицах. Индексы — на UPPER(...), ровно в том виде, который генерирует Django для icontains.
Нужно расширение pg_trgm (CREATE EXTENSION — права владельца БД; в docker-compose они есть).
"""

from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations

INDEXES = [
    ("accounts_user", "email"),
    ("accounts_user", "first_name"),
    ("accounts_user", "last_name"),
    ("accounts_supplierprofile", "company_name"),
    ("accounts_dealerprofile", "company_name"),
    ("orders_order", "title"),
    ("catalog_product", "name"),
]


def _name(table, column):
    return f"trgm_{table}_{column}"[:63]


class Migration(migrations.Migration):
    dependencies = [
        ("panel", "0001_initial"),
        ("accounts", "0005_dealerprofile_completed_orders_and_more"),
        ("orders", "0004_order_cancel_fault_order_completed_at"),
        ("catalog", "0004_product_photo_ids"),
    ]

    operations = [TrigramExtension()] + [
        migrations.RunSQL(
            sql=f'CREATE INDEX IF NOT EXISTS {_name(t, c)} ON {t} USING gin (UPPER("{c}") gin_trgm_ops);',
            reverse_sql=f"DROP INDEX IF EXISTS {_name(t, c)};",
        )
        for t, c in INDEXES
    ]
