import uuid
from decimal import Decimal

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("auctions", "0156_foundercartitem_checkout_origin"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CoinBakeryOrder",
            fields=[
                ("id", models.UUIDField(
                    default=uuid.uuid4, editable=False,
                    primary_key=True, serialize=False,
                )),
                ("description", models.TextField(blank=True)),
                ("recipient_address", models.CharField(max_length=66)),
                ("image", models.ImageField(
                    max_length=255, upload_to="coin_bakery/",
                )),
                ("image_sha256", models.CharField(max_length=64)),
                ("image_url", models.URLField(max_length=512)),
                ("price_usd", models.DecimalField(
                    decimal_places=2, default=Decimal("20.00"),
                    max_digits=18,
                )),
                ("binding_sha256", models.CharField(max_length=64)),
                ("status", models.CharField(
                    choices=[
                        ("awaiting_payment", "Awaiting payment"),
                        ("paid", "Paid — awaiting publication"),
                        ("publishing", "Publishing"),
                        ("published", "Published"),
                        ("review", "Requires review"),
                    ],
                    db_index=True, default="awaiting_payment",
                    max_length=24,
                )),
                ("paid_at", models.DateTimeField(blank=True, null=True)),
                ("published_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("asset", models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="bakery_order",
                    to="auctions.economyasset",
                )),
                ("buyer", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="coin_bakery_orders",
                    to=settings.AUTH_USER_MODEL,
                )),
                ("payment_intent", models.OneToOneField(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="bakery_order",
                    to="auctions.paymentintent",
                )),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(price_usd=Decimal("20.00")),
                        name="bakery_order_fixed_price",
                    ),
                ],
            },
        ),
    ]
