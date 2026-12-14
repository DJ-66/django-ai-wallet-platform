from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0142_profile_retry_source_fingerprint"),
    ]

    operations = [
        migrations.AlterField(
            model_name="wallettransaction",
            name="transaction_type",
            field=models.CharField(
                choices=[
                    ("transfer", "Transfer"),
                    ("tip", "Tip"),
                    ("unlock", "Premium Unlock"),
                    ("purchase", "Purchase"),
                    ("credit_purchase", "Credit Purchase"),
                    ("commission", "Commission"),
                    ("bonus", "Bonus"),
                    ("game", "Game"),
                    ("ai_message", "AI Message"),
                    ("autopost_subscription", "AutoPost Subscription"),
                    ("autopost_publication", "AutoPost Publication"),
                ],
                max_length=32,
            ),
        ),
        migrations.AddField(
            model_name="scheduledpublication",
            name="billing_retry_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
            ),
        ),
        migrations.CreateModel(
            name="AutoPostPublicationBillingReceipt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "publication",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="billing_receipt",
                        to="auctions.scheduledpublication",
                    ),
                ),
                (
                    "payment_transaction",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="autopost_publication_receipt",
                        to="auctions.wallettransaction",
                    ),
                ),
            ],
        ),
    ]
