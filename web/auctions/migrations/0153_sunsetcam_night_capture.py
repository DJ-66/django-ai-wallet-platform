from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0152_autopost_random_personality"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sunsetcamcapture",
            name="capture_type",
            field=models.CharField(
                max_length=16,
                choices=[
                    ("midnight", "Midnight"),
                    ("night_0230", "Night 02:30"),
                    ("morning", "Morning"),
                    ("midday", "Midday"),
                    ("sunset", "Sunset (legacy)"),
                    ("sunset_1", "Sunset 1"),
                    ("sunset_2", "Sunset 2"),
                    ("sunset_3", "Sunset 3"),
                    ("sunset_4", "Sunset 4"),
                ],
            ),
        ),
    ]
