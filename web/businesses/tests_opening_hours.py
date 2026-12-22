from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils.html import escape

from .forms import BusinessListingForm
from .models import BusinessListing


class BusinessOpeningHoursTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()

        cls.owner = User.objects.create_user(
            username="opening-hours-owner",
        )

        cls.other = User.objects.create_user(
            username="opening-hours-other",
        )

    def payload(self, **overrides):
        data = {
            "name": "Opening Hours Test Business",
            "industry": "services",
            "listing_origin": "own",
            "tos_accepted": "on",
        }
        data.update(overrides)
        return data

    def create_business(self, **overrides):
        data = {
            "name": "Test Business",
            "industry": "services",
            "owner": self.owner,
            "is_claimed": True,
        }
        data.update(overrides)
        return BusinessListing.objects.create(**data)

    def test_owner_can_create_edit_and_clear_hours(self):
        self.client.force_login(self.owner)

        hours = "Mon-Fri 08:00-18:00\nSaturday 09:00-12:00"

        response = self.client.post(
            reverse("businesses:create"),
            self.payload(opening_hours=hours),
        )
        self.assertEqual(response.status_code, 302)

        business = BusinessListing.objects.get(
            owner=self.owner,
            name="Opening Hours Test Business",
        )
        self.assertEqual(business.opening_hours, hours)

        edit_url = reverse(
            "businesses:edit", args=[business.slug]
        )

        response = self.client.post(
            edit_url,
            self.payload(opening_hours="Open 24 hours"),
        )
        self.assertEqual(response.status_code, 302)

        business.refresh_from_db()
        self.assertEqual(business.opening_hours, "Open 24 hours")

        response = self.client.post(
            edit_url,
            self.payload(opening_hours=""),
        )
        self.assertEqual(response.status_code, 302)

        business.refresh_from_db()
        self.assertEqual(business.opening_hours, "")

    def test_hours_visible_without_other_contact_fields(self):
        business = self.create_business(
            opening_hours="Monday 08:00-17:00",
        )

        response = self.client.get(
            reverse("businesses:detail", args=[business.slug])
        )

        self.assertContains(response, "business-opening-hours")
        self.assertContains(response, business.opening_hours)

    def test_blank_hours_hidden(self):
        business = self.create_business()

        self.assertEqual(business.opening_hours, "")

        response = self.client.get(
            reverse("businesses:detail", args=[business.slug])
        )

        self.assertNotContains(
            response, 'class="business-opening-hours"'
        )

    def test_hours_render_as_escaped_text(self):
        value = "<script>alert(1)</script>"

        business = self.create_business(opening_hours=value)

        response = self.client.get(
            reverse("businesses:detail", args=[business.slug])
        )

        self.assertContains(response, escape(value))
        self.assertNotContains(response, value)

    def test_non_owner_cannot_edit_hours(self):
        business = self.create_business(opening_hours="09:00-17:00")

        self.client.force_login(self.other)

        response = self.client.post(
            reverse("businesses:edit", args=[business.slug]),
            self.payload(opening_hours="Changed"),
        )

        self.assertEqual(response.status_code, 404)

        business.refresh_from_db()
        self.assertEqual(business.opening_hours, "09:00-17:00")

    def test_length_validation(self):
        form = BusinessListingForm(
            self.payload(opening_hours="x" * 501)
        )

        self.assertFalse(form.is_valid())
        self.assertIn("opening_hours", form.errors)

    def test_localized_labels(self):
        for lang, expected in (
            ("en", "Opening hours"),
            ("es", "Horario de atención"),
            ("pt", "Horário de funcionamento"),
        ):
            with self.subTest(language=lang):
                with translation.override(lang):
                    field = BusinessListingForm().fields["opening_hours"]
                    self.assertEqual(str(field.label), expected)
                    self.assertFalse(field.required)

    def test_database_default_preserved(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL compatibility test")

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT column_default
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = %s
                  AND column_name = %s
            """, [
                BusinessListing._meta.db_table,
                "opening_hours",
            ])

            row = cursor.fetchone()

        self.assertIsNotNone(row)
        self.assertIsNotNone(row[0])
        self.assertIn("''", row[0])
