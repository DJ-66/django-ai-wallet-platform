# WP04.9: Add Groups/Clubs industry choice.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("businesses", "0013_alter_businesslisting_industry"),
    ]

    operations = [
        migrations.AlterField(
            model_name="businesslisting",
            name="industry",
            field=models.CharField(
                choices=[
                    ("real_estate", "Real Estate"),
                    ("restaurant", "Restaurant"),
                    ("law_firm", "Law Firm"),
                    ("digital_business", "Digital Business"),
                    ("consultant", "Consultant"),
                    ("transportation", "Transportation"),
                    ("retail", "Retail"),
                    ("services", "Services"),
                    ("groups_clubs", "Groups/Clubs"),
                ],
                max_length=50,
            ),
        ),
    ]
