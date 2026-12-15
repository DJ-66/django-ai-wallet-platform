"""Final payment QR Admin acceptance tests."""

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from auctions.admin_other import UserProfileAdminPresetForm
from auctions.models import PaymentQRPreset, UserProfile


class PaymentQRAdminAcceptanceTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()

        cls.superuser = User.objects.create_superuser(
            username="qr-admin-fixture",
            email="admin@example.invalid",
            password="fixture-only-password",
        )

        cls.staff = User.objects.create_user(
            username="qr-staff-fixture",
            is_staff=True,
        )

        cls.profile, _ = UserProfile.objects.get_or_create(
            user=cls.staff
        )

        cls.title = PaymentQRPreset.objects.get(
            slug="buy-me-a-coffee"
        )

        cls.message = PaymentQRPreset.objects.get(
            slug="pay-me"
        )

    def test_admin_add_page(self):
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin:auctions_paymentqrpreset_add")
        )
        self.assertEqual(response.status_code, 200)
        for name in ("slug", "text_en", "text_es", "text_pt"):
            self.assertContains(response, f'name="{name}"')

    def test_admin_creates_preset(self):
        self.client.force_login(self.superuser)

        response = self.client.post(
            reverse("admin:auctions_paymentqrpreset_add"),
            {
                "slug": "admin-test-phrase",
                "text_en": "Support creativity",
                "text_es": "Apoya la creatividad",
                "text_pt": "Apoie a criatividade",
                "available_for_title": "on",
                "is_active": "on",
                "display_order": 150,
                "_save": "Save",
            },
        )

        self.assertEqual(response.status_code, 302)
        preset = PaymentQRPreset.objects.get(
            slug="admin-test-phrase"
        )
        self.assertEqual(
            preset.get_text("es"), "Apoya la creatividad"
        )

    def test_admin_edits_without_changing_slug(self):
        self.client.force_login(self.superuser)

        response = self.client.post(
            reverse(
                "admin:auctions_paymentqrpreset_change",
                args=[self.title.pk],
            ),
            {
                "slug": "unauthorized-slug-change",
                "text_en": "Updated phrase",
                "text_es": "Frase actualizada",
                "text_pt": "Frase atualizada",
                "available_for_title": "on",
                "is_active": "on",
                "display_order": 10,
                "_save": "Save",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.title.refresh_from_db()
        self.assertEqual(self.title.slug, "buy-me-a-coffee")
        self.assertEqual(self.title.text_en, "Updated phrase")

    def test_staff_without_permission_cannot_add(self):
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin:auctions_paymentqrpreset_add")
        )

        self.assertEqual(response.status_code, 403)

    def test_admin_cannot_delete_preset(self):
        self.client.force_login(self.superuser)

        response = self.client.post(
            reverse(
                "admin:auctions_paymentqrpreset_delete",
                args=[self.title.pk],
            ),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            PaymentQRPreset.objects.filter(pk=self.title.pk).exists()
        )

    def test_profile_admin_filters_placement(self):
        form = UserProfileAdminPresetForm(instance=self.profile)

        field = form.fields["payment_title_preset"]

        self.assertIn(self.title, field.queryset)
        self.assertNotIn(self.message, field.queryset)

    def test_profile_admin_excludes_inactive_new_selection(self):
        self.title.is_active = False
        self.title.save(update_fields=["is_active"])

        form = UserProfileAdminPresetForm(instance=self.profile)

        self.assertNotIn(
            self.title,
            form.fields["payment_title_preset"].queryset,
        )

    def test_profile_admin_retains_existing_inactive_selection(self):
        self.profile.payment_title_preset = self.title
        self.profile.save()

        self.title.is_active = False
        self.title.save(update_fields=["is_active"])

        form = UserProfileAdminPresetForm(instance=self.profile)

        self.assertIn(
            self.title,
            form.fields["payment_title_preset"].queryset,
        )

    def test_profile_admin_uses_restricted_form(self):
        model_admin = admin.site._registry[UserProfile]
        self.assertIs(
            model_admin.form,
            UserProfileAdminPresetForm,
        )
