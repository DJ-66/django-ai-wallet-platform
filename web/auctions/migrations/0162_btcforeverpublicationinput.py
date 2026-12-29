import django.db.models.deletion

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0161_btcforeverpaymentclaim"),
    ]

    operations = [
        migrations.CreateModel(
            name="BTCForeverPublicationInput",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "network",
                    models.CharField(max_length=8),
                ),
                (
                    "previous_txid",
                    models.CharField(max_length=64),
                ),
                (
                    "previous_vout",
                    models.PositiveBigIntegerField(),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "publication",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inputs",
                        to="auctions.btcforeverpublication",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=(
                            "network",
                            "previous_txid",
                            "previous_vout",
                        ),
                        name="btc_forever_unique_pub_input",
                    ),
                ],
            },
        ),
    ]
