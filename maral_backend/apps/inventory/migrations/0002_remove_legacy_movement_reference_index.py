from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="inventorymovement",
            name="invmove_idempotent_ref",
        ),
    ]
