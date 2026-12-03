"""
Отклики: один дилер — один отклик на заявку; новые статусы (Отправлен / Выбран / Не выбран / Заявка закрыта).

Раньше ограничение было «один товар — один раз», и у дилера с несколькими карточками могло быть
несколько откликов на одну заявку. Перед новым ограничением оставляем у каждой пары (заявка, дилер)
один отклик: активный, иначе самый свежий. Заказы, ссылавшиеся на удалённые дубли, остаются (offer=NULL).
"""

from django.db import migrations, models


def keep_one_offer_per_dealer(apps, schema_editor):
    DemandOffer = apps.get_model("procurement", "DemandOffer")
    groups = {}
    for offer in DemandOffer.objects.order_by("-updated_at", "-pk"):
        groups.setdefault((offer.demand_id, offer.dealer_id), []).append(offer)
    duplicates = []
    for offers in groups.values():
        if len(offers) < 2:
            continue
        keep = next((o for o in offers if o.status == "active"), offers[0])  # активный, иначе самый свежий
        duplicates += [o.pk for o in offers if o.pk != keep.pk]
    DemandOffer.objects.filter(pk__in=duplicates).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0004_user_blocked_at_user_blocked_by_user_blocked_reason"),
        ("listings", "0001_initial"),
        ("procurement", "0001_initial"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="demandoffer",
            options={"ordering": ["-created_at"], "verbose_name": "отклик дилера", "verbose_name_plural": "отклики дилеров"},
        ),
        migrations.RemoveConstraint(model_name="demandoffer", name="offer_unique_listing_per_demand"),
        migrations.AlterField(
            model_name="demandoffer",
            name="status",
            field=models.CharField(
                choices=[
                    ("active", "Отправлен"),
                    ("ordered", "Выбран (заказ оформлен)"),
                    ("not_selected", "Не выбран"),
                    ("demand_closed", "Заявка закрыта"),
                    ("withdrawn", "Отозван"),
                ],
                db_index=True,
                default="active",
                max_length=16,
                verbose_name="статус",
            ),
        ),
        migrations.RunPython(keep_one_offer_per_dealer, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="demandoffer",
            constraint=models.UniqueConstraint(fields=("demand", "dealer"), name="offer_unique_dealer_per_demand"),
        ),
    ]
