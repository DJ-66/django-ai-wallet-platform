from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0135_premium_post_cover"),
    ]

    operations = [
        migrations.AddField(
            model_name="alltagspromotion",
            name="premium_at_purchase",
            field=models.BooleanField(
                db_default=False,
                default=False,
                editable=False,
            ),
        ),
    ]
