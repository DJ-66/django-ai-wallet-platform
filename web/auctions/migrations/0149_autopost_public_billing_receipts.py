from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0148_autopost_public_billing_mode"),
    ]

    operations = [
        migrations.AddField(
            model_name="autopostpublication",
            name="billing_mode",
            field=models.CharField(
                choices=[
                    ("legacy", "Legacy"),
                    ("pay_per_post", "Pay per publication"),
                ],
                db_default="legacy",
                default="legacy",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="autopostpublication",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="autopostpublicationbillingreceipt",
            name="publication",
            field=models.OneToOneField(
                to="auctions.scheduledpublication",
                related_name="billing_receipt",
                on_delete=django.db.models.deletion.PROTECT,
                null=True,
                blank=True,
            ),
        ),
        migrations.AddField(
            model_name="autopostpublicationbillingreceipt",
            name="public_publication",
            field=models.OneToOneField(
                to="auctions.autopostpublication",
                related_name="publication_billing_receipt",
                on_delete=django.db.models.deletion.PROTECT,
                null=True,
                blank=True,
            ),
        ),
        migrations.AddConstraint(
            model_name="autopostpublicationbillingreceipt",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        publication__isnull=False,
                        public_publication__isnull=True,
                    )
                    | models.Q(
                        publication__isnull=True,
                        public_publication__isnull=False,
                    )
                ),
                name="autopost_receipt_exactly_one_publication",
            ),
        ),
    ]
