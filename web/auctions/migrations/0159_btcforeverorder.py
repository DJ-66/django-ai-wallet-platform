import uuid
from decimal import Decimal

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("auctions", "0159_feedpost_profile_only"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BTCForeverOrder",
            fields=[
                ("id", models.UUIDField(
                    primary_key=True,
                    default=uuid.uuid4,
                    editable=False,
                    serialize=False,
                )),
                ("message", models.CharField(max_length=75)),
                ("payment_method", models.CharField(
                    max_length=8, blank=True, default="",
                    choices=[
                        ("btc", "BTC"),
                        ("doge", "DOGE"),
                        ("sui", "SUI"),
                    ],
                )),
                ("payment_binding_sha256", models.CharField(
                    max_length=64, blank=True, default="",
                )),
                ("binding_sha256", models.CharField(max_length=64)),
                ("price_usd", models.DecimalField(
                    max_digits=18,
                    decimal_places=2,
                    default=Decimal("7.00"),
                )),
                ("status", models.CharField(
                    max_length=24,
                    db_index=True,
                    default="review",
                    choices=[
                        ("review", "Awaiting content review"),
                        ("rejected", "Rejected"),
                        ("approved", "Approved for payment"),
                        ("awaiting_payment", "Awaiting payment"),
                        ("payment_review", "Payment verification required"),
                        ("paid", "Verified payment"),
                        ("prepared", "Publication prepared"),
                        ("submitted", "Publication submitted"),
                        ("confirmed", "Publication confirmed"),
                        ("reorg", "Blockchain confirmation changed"),
                    ],
                )),
                ("consented_at", models.DateTimeField()),
                ("reviewed_at", models.DateTimeField(
                    null=True, blank=True,
                )),
                ("approved_binding_sha256", models.CharField(
                    max_length=64, blank=True, default="",
                )),
                ("paid_at", models.DateTimeField(
                    null=True, blank=True,
                )),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("buyer", models.ForeignKey(
                    to=settings.AUTH_USER_MODEL,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="btc_forever_orders",
                )),
                ("reviewer", models.ForeignKey(
                    to=settings.AUTH_USER_MODEL,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="btc_forever_reviewed_orders",
                    null=True, blank=True,
                )),
                ("payment_intent", models.OneToOneField(
                    to="auctions.paymentintent",
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="btc_forever_order",
                    null=True, blank=True,
                )),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(price_usd=Decimal("7.00")),
                        name="btc_forever_fixed_price",
                    ),
                ],
            },
        ),
    ]
