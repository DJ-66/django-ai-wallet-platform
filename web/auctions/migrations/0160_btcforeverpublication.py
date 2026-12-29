from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("auctions", "0159_btcforeverorder"),
    ]

    operations = [
        migrations.CreateModel(
            name="BTCForeverPublication",
            fields=[
                ("order", models.OneToOneField(to="auctions.btcforeverorder", on_delete=models.PROTECT, related_name="publication")),
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("network", models.CharField(max_length=8)),
                ("binding_sha256", models.CharField(max_length=64)),
                ("message_sha256", models.CharField(max_length=64)),
                ("txid", models.CharField(max_length=64, unique=True)),
                ("signed_hex", models.TextField(editable=False)),
                ("status", models.CharField(max_length=12, default="prepared", choices=[("prepared", "Prepared"), ("submitted", "Submitted"), ("confirmed", "Confirmed"), ("reorg", "Reorganization")])),
                ("op_return_vout", models.PositiveIntegerField()),
                ("fee_sats", models.PositiveBigIntegerField(null=True, blank=True)),
                ("block_height", models.PositiveBigIntegerField(null=True, blank=True)),
                ("block_hash", models.CharField(max_length=64, blank=True, default="")),
                ("block_transaction_count", models.PositiveIntegerField(null=True, blank=True)),
                ("block_tx_index", models.PositiveIntegerField(null=True, blank=True)),
                ("confirmations", models.PositiveIntegerField(default=0)),
                ("verified_at", models.DateTimeField(null=True, blank=True)),
                ("visible", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
