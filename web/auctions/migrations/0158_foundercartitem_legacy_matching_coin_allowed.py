from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("auctions", "0157_coinbakeryorder"),
    ]

    operations = [
        migrations.AddField(
            model_name="foundercartitem",
            name="legacy_matching_coin_allowed",
            field=models.BooleanField(default=True, db_default=True),
        ),
    ]
