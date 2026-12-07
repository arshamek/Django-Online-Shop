from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0002_remove_legacy_option_signature_index"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="productvariant",
            constraint=models.UniqueConstraint(
                condition=models.Q(("option_signature__gt", "")),
                fields=("product", "option_signature"),
                name="variant_product_signature_uniq",
            ),
        ),
    ]
