from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0164_btc_forever_customer_authorization"),
    ]

    operations = [
        migrations.AlterField(
            model_name="userprofile",
            name="whatsapp",
            field=models.CharField(blank=True, max_length=255),
        ),
    ]
