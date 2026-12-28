from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", '0158_foundercartitem_legacy_matching_coin_allowed'),
    ]

    operations = [
        migrations.AddField(
            model_name="feedpost",
            name="profile_only",
            field=models.BooleanField(
                default=False,
                db_default=False,
            ),
        ),
    ]
