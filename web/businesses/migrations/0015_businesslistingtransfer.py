from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("businesses", "0014_alter_businesslisting_industry"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(
            model_name="businesslisting",
            name="idbd_created",
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name="BusinessListingTransfer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("pending", "Pending"), ("accepted", "Accepted"), ("cancelled", "Cancelled"), ("declined", "Declined")], default="pending", max_length=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="transfers", to="businesses.businesslisting")),
                ("sender", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="sent_business_transfers", to=settings.AUTH_USER_MODEL)),
                ("recipient", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="received_business_transfers", to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [models.UniqueConstraint(condition=models.Q(status="pending"), fields=("business",), name="business_single_pending_transfer")]},
        ),
    ]
