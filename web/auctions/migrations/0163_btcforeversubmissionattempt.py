from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0162_btcforeverpublicationinput"),
    ]

    operations = [
        migrations.CreateModel(
            name="BTCForeverSubmissionAttempt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "publication",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="submission_attempt",
                        to="auctions.btcforeverpublication",
                    ),
                ),
                (
                    "txid",
                    models.CharField(
                        max_length=64,
                        unique=True,
                    ),
                ),
                (
                    "binding_sha256",
                    models.CharField(max_length=64),
                ),
                (
                    "signed_sha256",
                    models.CharField(max_length=64),
                ),
                (
                    "state",
                    models.CharField(
                        max_length=8,
                        choices=[
                            ("claimed", "Submission claimed"),
                            ("accepted", "Submission acknowledged"),
                        ],
                        default="claimed",
                    ),
                ),
                (
                    "claimed_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "accepted_at",
                    models.DateTimeField(
                        null=True,
                        blank=True,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                state="claimed",
                                accepted_at__isnull=True,
                            )
                            | models.Q(
                                state="accepted",
                                accepted_at__isnull=False,
                            )
                        ),
                        name="btc_forever_submission_attempt_state",
                    ),
                ],
            },
        ),
    ]
