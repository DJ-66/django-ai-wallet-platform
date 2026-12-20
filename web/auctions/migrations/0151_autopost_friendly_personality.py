from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0150_autopost_public_scheduler_state"),
    ]

    operations = [
        migrations.AlterField(
            model_name="autopostconfiguration",
            name="personality",
            field=models.CharField(
                max_length=20,
                choices=[
                    ("flirty", "Flirty"),
                    ("snarky", "Snarky"),
                    ("savage", "Savage"),
                    ("dominatrix", "Dominatrix"),
                    ("friendly", "Friendly"),
                ],
                default="snarky",
            ),
        ),
    ]
