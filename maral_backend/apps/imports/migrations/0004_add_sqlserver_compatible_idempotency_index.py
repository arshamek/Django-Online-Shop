from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("imports", "0003_remove_legacy_idempotency_index"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="importjob",
            constraint=models.UniqueConstraint(
                condition=models.Q(("idempotency_key__gt", "")),
                fields=("idempotency_key",),
                name="importjob_idem_uniq",
            ),
        ),
    ]
