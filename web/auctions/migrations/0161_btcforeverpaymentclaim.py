from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0160_btcforeverpublication"),
    ]

    operations = [
        migrations.CreateModel(
            name="BTCForeverPaymentClaim",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("rail", models.CharField(max_length=16)),
                (
                    "external_id",
                    models.CharField(max_length=128),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "order",
                    models.ForeignKey(
                        on_delete=(
                            django.db.models.deletion.PROTECT
                        ),
                        related_name="payment_claims",
                        to="auctions.btcforeverorder",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("rail", "external_id"),
                        name="btc_forever_unique_payment_claim",
                    ),
                ],
            },
        ),
    ]
