from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0144_payment_qr_presets"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="payment_title_preset",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="auctions.paymentqrpreset",
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="payment_subtitle_preset",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="auctions.paymentqrpreset",
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="payment_message_preset",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="auctions.paymentqrpreset",
            ),
        ),
    ]
