from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("businesses", "0017_businesscontenttranslation"),
    ]

    operations = [
        migrations.AddField(
            model_name="businesslisting",
            name="opening_hours",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=500,
                verbose_name="Opening hours",
            ),
        ),
    ]
