from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0149_autopost_public_billing_receipts"),
    ]

    operations = [
        migrations.AddField(
            model_name="autopostconfiguration",
            name="public_next_check_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                db_index=True,
            ),
        ),
        migrations.AddField(
            model_name="autopostconfiguration",
            name="public_last_error",
            field=models.TextField(
                blank=True,
                default="",
                db_default="",
            ),
        ),
    ]
