from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0002_phase8"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="payment",
            name="payment_provider_ref_uniq",
        ),
        migrations.RemoveConstraint(
            model_name="paymenttransaction",
            name="paytx_event_uniq",
        ),
    ]
