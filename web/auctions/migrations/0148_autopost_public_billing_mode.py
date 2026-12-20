from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0147_recurring_events_and_comments"),
    ]

    operations = [
        migrations.AddField(
            model_name="autopostconfiguration",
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
            model_name="autopostconfiguration",
            name="pay_per_post_authorized_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
            ),
        ),
    ]
