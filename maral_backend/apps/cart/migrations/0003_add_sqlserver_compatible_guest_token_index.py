from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cart", "0002_remove_legacy_guest_token_index"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="cart",
            constraint=models.UniqueConstraint(
                condition=models.Q(("guest_token_hash__gt", "")),
                fields=("guest_token_hash",),
                name="cart_guest_token_uniq",
            ),
        ),
    ]
