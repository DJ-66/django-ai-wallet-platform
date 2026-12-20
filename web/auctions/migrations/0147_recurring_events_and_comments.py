from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0146_seed_payment_qr_presets"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="event",
            name="recurrence_frequency",
            field=models.CharField(
                max_length=10,
                choices=[
                    ("once", "One time"),
                    ("daily", "Daily"),
                    ("weekly", "Weekly"),
                    ("monthly", "Monthly"),
                ],
                default="once",
                db_default="once",
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="recurrence_weekdays",
            field=models.JSONField(
                default=list, blank=True,
                db_default=models.Value([], output_field=models.JSONField()),
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="recurrence_until",
            field=models.DateField(
                null=True, blank=True,
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="recurrence_timezone",
            field=models.CharField(
                max_length=64,
                default="America/Asuncion",
                db_default="America/Asuncion",
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="recurrence_skipped_dates",
            field=models.JSONField(
                default=list, blank=True,
                db_default=models.Value([], output_field=models.JSONField()),
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="discussion_enabled",
            field=models.BooleanField(default=True, db_default=True),
        ),
        migrations.CreateModel(
            name="EventComment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "content",
                    models.TextField(max_length=1000),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "deleted_at",
                    models.DateTimeField(
                        null=True, blank=True,
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="comments",
                        to="auctions.event",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="event_comments",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "parent",
                    models.ForeignKey(
                        null=True,
                        blank=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="replies",
                        to="auctions.eventcomment",
                    ),
                ),
            ],
            options={
                "ordering": ["created_at", "pk"],
            },
        ),
    ]
