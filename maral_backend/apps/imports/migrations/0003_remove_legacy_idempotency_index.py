from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("imports", "0002_relations"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="importjob",
            name="importjob_idem_uniq",
        ),
    ]
