"""
CUT18D V2.2C — Corrected Payment QR preset library migration.

Additive only: creates the PaymentQRPreset model with exactly three
translation fields (text_en, text_es, text_pt) and placement booleans.
No data seeding; no alterations to existing models.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0143_autopost_publication_billing"),
    ]

    operations = [
        migrations.CreateModel(
            name="PaymentQRPreset",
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
                    "slug",
                    models.SlugField(
                        max_length=80,
                        unique=True,
                        help_text=(
                            "Stable identifier; never changes after "
                            "creation."
                        ),
                    ),
                ),
                (
                    "text_en",
                    models.TextField(),
                ),
                (
                    "text_es",
                    models.TextField(),
                ),
                (
                    "text_pt",
                    models.TextField(),
                ),
                (
                    "available_for_title",
                    models.BooleanField(default=False),
                ),
                (
                    "available_for_subtitle",
                    models.BooleanField(default=False),
                ),
                (
                    "available_for_bottom_message",
                    models.BooleanField(default=False),
                ),
                (
                    "is_active",
                    models.BooleanField(default=True),
                ),
                (
                    "display_order",
                    models.PositiveIntegerField(default=0),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True),
                ),
            ],
            options={
                "verbose_name": "Payment QR Preset",
                "verbose_name_plural": "Payment QR Presets",
                "ordering": ["display_order", "pk"],
            },
        ),
    ]
