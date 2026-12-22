from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0154_affiliate_commission_ledger"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddIndex(
            model_name="affiliatecommission",
            index=models.Index(
                fields=["affiliate_id_snapshot", "earned_at"],
                name="aff_snapshot_earned_idx",
            ),
        ),
        migrations.CreateModel(
            name="AffiliatePayoutAllocation",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("amount_credits", models.DecimalField(
                    max_digits=20, decimal_places=2,
                )),
                ("created_at", models.DateTimeField(
                    auto_now_add=True,
                )),
                ("commission", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="allocations",
                    to="auctions.affiliatecommission",
                )),
                ("payout", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="allocations",
                    to="auctions.affiliateweeklypayout",
                )),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=["payout", "commission"],
                        name="aff_unique_payout_event",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(amount_credits__gt=0),
                        name="aff_positive_allocation",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="AffiliateCommissionReversal",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("verification_reference", models.CharField(
                    max_length=160, unique=True,
                )),
                ("reason", models.CharField(max_length=255)),
                ("verified_by_id_snapshot", models.PositiveBigIntegerField(
                    editable=False,
                )),
                ("paid_credits", models.DecimalField(
                    max_digits=20, decimal_places=2,
                )),
                ("cancelled_credits", models.DecimalField(
                    max_digits=20, decimal_places=2,
                )),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("commission", models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="exceptional_reversal",
                    to="auctions.affiliatecommission",
                )),
                ("verified_by", models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="+",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                paid_credits__gte=0,
                                cancelled_credits__gte=0,
                                verified_by_id_snapshot__gt=0,
                            )
                            & (
                                models.Q(paid_credits__gt=0)
                                | models.Q(cancelled_credits__gt=0)
                            )
                        ),
                        name="aff_valid_reversal_amounts",
                    ),
                ],
            },
        ),
    ]
