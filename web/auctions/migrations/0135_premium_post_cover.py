from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0121_feedpost_deleted_at"),
    ]

    operations = [
        migrations.CreateModel(
            name="PremiumPostCover",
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
                    "artwork",
                    models.ImageField(
                        upload_to="feed/premium_covers/",
                    ),
                ),
                (
                    "show_text",
                    models.BooleanField(default=False),
                ),
                (
                    "text_position",
                    models.CharField(
                        choices=[
                            ("top", "Top"),
                            ("center", "Center"),
                            ("bottom", "Bottom"),
                        ],
                        default="bottom",
                        max_length=10,
                    ),
                ),
                (
                    "title_size",
                    models.PositiveSmallIntegerField(
                        default=56,
                    ),
                ),
                (
                    "artwork_zoom",
                    models.PositiveSmallIntegerField(
                        default=100,
                    ),
                ),
                (
                    "artwork_position_x",
                    models.PositiveSmallIntegerField(
                        default=50,
                    ),
                ),
                (
                    "artwork_position_y",
                    models.PositiveSmallIntegerField(
                        default=50,
                    ),
                ),
                (
                    "title_en",
                    models.CharField(
                        blank=True, default="", max_length=120,
                    ),
                ),
                (
                    "title_es",
                    models.CharField(
                        blank=True, default="", max_length=120,
                    ),
                ),
                (
                    "title_pt",
                    models.CharField(
                        blank=True, default="", max_length=120,
                    ),
                ),
                (
                    "subtitle_en",
                    models.CharField(
                        blank=True, default="", max_length=200,
                    ),
                ),
                (
                    "subtitle_es",
                    models.CharField(
                        blank=True, default="", max_length=200,
                    ),
                ),
                (
                    "subtitle_pt",
                    models.CharField(
                        blank=True, default="", max_length=200,
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True),
                ),
                (
                    "post",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="premium_cover",
                        to="auctions.feedpost",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            title_size__gte=32,
                            title_size__lte=96,
                        ),
                        name="premium_cover_title_size_range",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            artwork_zoom__gte=100,
                            artwork_zoom__lte=300,
                        ),
                        name="premium_cover_zoom_range",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            artwork_position_x__gte=0,
                            artwork_position_x__lte=100,
                        ),
                        name="premium_cover_x_range",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            artwork_position_y__gte=0,
                            artwork_position_y__lte=100,
                        ),
                        name="premium_cover_y_range",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            text_position__in=[
                                "top", "center", "bottom",
                            ],
                        ),
                        name="premium_cover_text_position_valid",
                    ),
                ],
            },
        ),
    ]
