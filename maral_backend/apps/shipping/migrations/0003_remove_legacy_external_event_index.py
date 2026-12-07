from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("shipping", "0002_phase8"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="shipmentevent",
            name="shipevent_external_uniq",
        ),
    ]
