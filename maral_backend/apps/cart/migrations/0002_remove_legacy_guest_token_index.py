from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("cart", "0001_initial"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="cart",
            name="cart_guest_token_uniq",
        ),
    ]
