from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0136_alltags_premium_at_purchase"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="email_notifications_enabled",
            field=models.BooleanField(
                default=True,
                help_text="Receive optional FANZ email notifications.",
            ),
        ),
    ]
