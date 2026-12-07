from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0002_remove_legacy_movement_reference_index"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="inventorymovement",
            constraint=models.UniqueConstraint(
                condition=models.Q(("reference_id__gt", "")),
                fields=("item", "movement_type", "reference_type", "reference_id"),
                name="invmove_idempotent_ref",
            ),
        ),
    ]
