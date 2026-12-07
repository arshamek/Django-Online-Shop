from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0003_remove_legacy_external_reference_indexes"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.UniqueConstraint(
                condition=models.Q(("provider_ref__gt", "")),
                fields=("provider", "provider_ref"),
                name="payment_provider_ref_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymenttransaction",
            constraint=models.UniqueConstraint(
                condition=models.Q(("event_id__gt", "")),
                fields=("payment", "kind", "event_id"),
                name="paytx_event_uniq",
            ),
        ),
    ]
