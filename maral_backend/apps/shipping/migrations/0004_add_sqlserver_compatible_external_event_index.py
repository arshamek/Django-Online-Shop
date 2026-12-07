from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("shipping", "0003_remove_legacy_external_event_index"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="shipmentevent",
            constraint=models.UniqueConstraint(
                condition=models.Q(("external_id__gt", "")),
                fields=("shipment", "external_id"),
                name="shipevent_external_uniq",
            ),
        ),
    ]
