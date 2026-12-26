# Generated migration for Task 1 — persist checkout origin on FounderCartItem.
# Nullable to avoid guessing historical origins; existing records keep NULL.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0155_affiliate_event_accounting"),
    ]

    operations = [
        migrations.AddField(
            model_name="foundercartitem",
            name="checkout_origin",
            field=models.CharField(
                choices=[
                    ("tienda", "FANZ Tienda"),
                    ("sui", "Sui Coin Bakery"),
                ],
                max_length=8,
                null=True,
                blank=True,
            ),
        ),
    ]
