from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0163_btcforeversubmissionattempt"),
    ]

    operations = [
        migrations.AddField(
            model_name="btcforeverorder",
            name="customer_authorized_at",
            field=models.DateTimeField(
                null=True,
                blank=True,
            ),
        ),
        migrations.AddField(
            model_name="btcforeverorder",
            name="customer_authorized_binding_sha256",
            field=models.CharField(
                max_length=64,
                blank=True,
                default="",
            ),
        ),
    ]
