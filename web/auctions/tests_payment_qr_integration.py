"""Integrated acceptance tests for multilingual QR presets."""

import hashlib
import json
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db.models import ProtectedError
from django.test import TestCase, RequestFactory
from django.utils.translation import override

from auctions.forms import UserProfileForm
from auctions.models import (
    BidWallet,
    PaymentQRPreset,
    UserProfile,
    UserProfileTranslation,
)
from auctions.profile_localization import (
    PROFILE_FIELDS,
    localize_public_profile,
    profile_source_fingerprint,
)
from auctions.management.commands.localize_profiles import Command


class PaymentQRIntegrationTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="QRFixture"
        )
        cls.profile, _ = UserProfile.objects.get_or_create(
            user=cls.user
        )
        cls.profile.payment_card_title = "Legacy title"
        cls.profile.payment_card_subtitle = "Legacy subtitle"
        cls.profile.bank_payment_notes = "Legacy payment notes"
        cls.profile.bank_qr_image = "payment_qr/test.png"
        cls.profile.save()

        cls.wallet, _ = BidWallet.objects.get_or_create(
            user=cls.user
        )
        cls.wallet.credits = 500
        cls.wallet.save(update_fields=["credits"])

        cls.title = PaymentQRPreset.objects.get(
            slug="buy-me-a-coffee"
        )
        cls.subtitle = PaymentQRPreset.objects.get(
            slug="thank-you-for-your-support"
        )
        cls.message = PaymentQRPreset.objects.get(
            slug="pay-me"
        )

    def select_presets(self):
        self.profile.payment_title_preset = self.title
        self.profile.payment_subtitle_preset = self.subtitle
        self.profile.payment_message_preset = self.message
        self.profile.save()

    def form_data(self, **overrides):
        data = {
            "payment_card_title": self.profile.payment_card_title,
            "payment_card_subtitle": self.profile.payment_card_subtitle,
            "bank_payment_notes": self.profile.bank_payment_notes,
        }
        data.update(overrides)
        return data

    def form(self, data=None):
        return UserProfileForm(
            data=data,
            instance=self.profile,
            user=self.user,
        )

    def test_seed_inventory(self):
        self.assertEqual(PaymentQRPreset.objects.count(), 12)

    def test_seed_placement_counts(self):
        for field, count in (
            ("available_for_title", 6),
            ("available_for_subtitle", 7),
            ("available_for_bottom_message", 6),
        ):
            self.assertEqual(
                PaymentQRPreset.objects.filter(
                    is_active=True, **{field: True}
                ).count(),
                count,
            )

    def test_all_seed_presets_validate(self):
        for preset in PaymentQRPreset.objects.all():
            preset.full_clean()

    def test_form_placement_filtering(self):
        form = self.form()
        for name, preset in (
            ("payment_title_preset", self.title),
            ("payment_subtitle_preset", self.subtitle),
            ("payment_message_preset", self.message),
        ):
            self.assertIn(
                preset, form.fields[name].queryset
            )

        self.assertNotIn(
            self.message,
            form.fields["payment_title_preset"].queryset,
        )

    def test_localized_dropdown_labels(self):
        for language in ("en", "es", "pt"):
            with override(language):
                field = self.form().fields[
                    "payment_title_preset"
                ]
                self.assertEqual(
                    field.label_from_instance(self.title),
                    self.title.get_text(language),
                )

    def test_wrong_placement_rejected(self):
        form = self.form(self.form_data(
            payment_title_preset=self.message.pk
        ))
        self.assertFalse(form.is_valid())
        self.assertIn("payment_title_preset", form.errors)

    def test_inactive_new_selection_rejected(self):
        self.title.is_active = False
        self.title.save(update_fields=["is_active"])

        form = self.form(self.form_data(
            payment_title_preset=self.title.pk
        ))
        self.assertFalse(form.is_valid())
        self.assertIn("payment_title_preset", form.errors)

    def test_existing_inactive_selection_preserved(self):
        self.select_presets()
        self.title.is_active = False
        self.title.save(update_fields=["is_active"])

        form = self.form(self.form_data(
            payment_title_preset=self.title.pk
        ))
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.payment_title_preset_id,
            self.title.pk,
        )

    def test_omitted_preset_fields_preserved(self):
        self.select_presets()

        form = self.form(self.form_data())
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.payment_title_preset_id,
            self.title.pk,
        )
        self.assertEqual(
            self.profile.payment_subtitle_preset_id,
            self.subtitle.pk,
        )
        self.assertEqual(
            self.profile.payment_message_preset_id,
            self.message.pk,
        )

    def test_select_and_remove_presets_preserves_custom_text(self):
        form = self.form(self.form_data(
            payment_title_preset=self.title.pk,
            payment_subtitle_preset=self.subtitle.pk,
            payment_message_preset=self.message.pk,
        ))
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.payment_title_preset_id,
            self.title.pk,
        )

        form = self.form(self.form_data(
            payment_title_preset="",
            payment_subtitle_preset="",
            payment_message_preset="",
        ))
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.payment_title_preset_id)
        self.assertIsNone(self.profile.payment_subtitle_preset_id)
        self.assertIsNone(self.profile.payment_message_preset_id)
        self.assertEqual(
            self.profile.payment_card_title, "Legacy title"
        )
        self.assertEqual(
            self.profile.payment_card_subtitle, "Legacy subtitle"
        )
        self.assertEqual(
            self.profile.bank_payment_notes, "Legacy payment notes"
        )

    def test_referenced_preset_protected(self):
        self.select_presets()
        with self.assertRaises(ProtectedError):
            self.title.delete()

    def test_public_multilingual_rendering(self):
        self.select_presets()

        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                response = self.client.get(
                    "/QRFixture/", {"lang": language}
                )
                self.assertEqual(response.status_code, 200)
                for preset in (
                    self.title, self.subtitle, self.message
                ):
                    self.assertContains(
                        response, preset.get_text(language)
                    )

    def test_public_legacy_translation_preserved(self):
        UserProfileTranslation.objects.create(
            profile=self.profile,
            language="es",
            payment_card_title="Titulo manual",
            payment_card_subtitle="Subtitulo manual",
            bank_payment_notes="Notas manuales",
        )

        self.select_presets()

        self.profile.payment_title_preset = None
        self.profile.payment_subtitle_preset = None
        self.profile.payment_message_preset = None
        self.profile.save()

        response = self.client.get(
            "/QRFixture/", {"lang": "es"}
        )
        self.assertContains(response, "Titulo manual")
        self.assertContains(response, "Subtitulo manual")
        self.assertContains(response, "Notas manuales")

    def test_public_inactive_preset_rendering(self):
        self.select_presets()
        self.title.is_active = False
        self.title.save(update_fields=["is_active"])

        response = self.client.get(
            "/QRFixture/", {"lang": "es"}
        )
        self.assertContains(
            response, self.title.get_text("es")
        )

    def test_legacy_fingerprint_unchanged(self):
        sources = {
            field: getattr(self.profile, field) or ""
            for field in PROFILE_FIELDS
        }
        payload = json.dumps(
            sources,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        expected = hashlib.sha256(
            payload.encode("utf-8")
        ).hexdigest()

        self.assertEqual(
            profile_source_fingerprint(self.profile),
            expected,
        )

    def test_preset_selection_changes_fingerprint(self):
        original = profile_source_fingerprint(self.profile)
        self.select_presets()
        self.assertNotEqual(
            profile_source_fingerprint(self.profile),
            original,
        )

    def test_preset_fields_skip_localization(self):
        self.select_presets()
        self.profile.display_name = ""
        self.profile.bio = ""
        self.profile.save()

        self.assertEqual(
            Command.pending_fields(self.profile), 0
        )

        with patch(
            "auctions.profile_localization.translate_profile_text"
        ) as translate:
            result = localize_public_profile(
                self.profile, provider=object()
            )

        translate.assert_not_called()
        self.assertEqual(result, [])

    def test_unselected_title_remains_eligible(self):
        self.select_presets()
        self.profile.display_name = ""
        self.profile.bio = ""
        self.profile.payment_title_preset = None
        self.profile.save()

        self.assertEqual(
            Command.pending_fields(self.profile), 3
        )

    def test_preset_admin_add_form_constructs(self):
        model_admin = admin.site._registry[PaymentQRPreset]
        request = RequestFactory().get("/admin/")
        request.user = get_user_model().objects.create_superuser(
            username="preset-form-admin",
            email="fixture@example.invalid",
            password=None,
        )

        form_class = model_admin.get_form(request)
        self.assertIn("slug", form_class.base_fields)
        self.assertIn("text_en", form_class.base_fields)
        self.assertIn("text_es", form_class.base_fields)
        self.assertIn("text_pt", form_class.base_fields)
        self.assertNotIn("created_at", form_class.base_fields)


    def test_creator_http_select_presets(self):
        from django.urls import reverse

        self.client.force_login(self.user)

        response = self.client.post(
            reverse("edit_profile"),
            self.form_data(
                tos_accepted="on",
                payment_title_preset=self.title.pk,
                payment_subtitle_preset=self.subtitle.pk,
                payment_message_preset=self.message.pk,
            ),
        )

        self.assertEqual(response.status_code, 302)

        self.profile.refresh_from_db()

        self.assertEqual(
            self.profile.payment_title_preset_id,
            self.title.pk,
        )
        self.assertEqual(
            self.profile.payment_subtitle_preset_id,
            self.subtitle.pk,
        )
        self.assertEqual(
            self.profile.payment_message_preset_id,
            self.message.pk,
        )
        self.assertEqual(
            self.profile.payment_card_title, "Legacy title"
        )
        self.assertEqual(
            self.profile.payment_card_subtitle, "Legacy subtitle"
        )
        self.assertEqual(
            self.profile.bank_payment_notes, "Legacy payment notes"
        )

    def test_creator_http_restore_custom_text(self):
        from django.urls import reverse

        self.select_presets()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("edit_profile"),
            self.form_data(
                tos_accepted="on",
                payment_title_preset="",
                payment_subtitle_preset="",
                payment_message_preset="",
            ),
        )

        self.assertEqual(response.status_code, 302)

        self.profile.refresh_from_db()

        self.assertIsNone(self.profile.payment_title_preset_id)
        self.assertIsNone(self.profile.payment_subtitle_preset_id)
        self.assertIsNone(self.profile.payment_message_preset_id)

        self.assertEqual(
            self.profile.payment_card_title, "Legacy title"
        )
        self.assertEqual(
            self.profile.payment_card_subtitle, "Legacy subtitle"
        )
        self.assertEqual(
            self.profile.bank_payment_notes, "Legacy payment notes"
        )

    def test_creator_http_localized_interface(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)

        for language, label in (
            ("en", "Payment card title preset"),
            ("es", "Título predefinido de pago"),
            ("pt", "Título de pagamento predefinido"),
            ("pt-br", "Título de pagamento predefinido"),
        ):
            with self.subTest(language=language):
                self.client.cookies[
                    settings.LANGUAGE_COOKIE_NAME
                ] = language

                response = self.client.get(
                    reverse("edit_profile")
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, label)
                self.assertContains(
                    response, self.title.get_text(language)
                )

                for name in (
                    "payment_title_preset",
                    "payment_subtitle_preset",
                    "payment_message_preset",
                ):
                    self.assertContains(
                        response, f'name="{name}"'
                    )

    def test_regional_preset_language_resolution(self):
        for regional, canonical in (
            ("pt-br", "pt"),
            ("pt-BR", "pt"),
            ("pt_BR", "pt"),
            ("es-PY", "es"),
            ("en-US", "en"),
        ):
            with self.subTest(language=regional):
                for preset in (
                    self.title, self.subtitle, self.message
                ):
                    self.assertEqual(
                        preset.get_text(regional),
                        preset.get_text(canonical),
                    )
