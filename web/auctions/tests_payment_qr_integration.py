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
            ("en", "Payment card title"),
            ("es", "Título de la tarjeta de pago"),
            ("pt", "Título do cartão de pagamento"),
            ("pt-br", "Título do cartão de pagamento"),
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


    def test_ux_manual_payment_fields_removed(self):
        form = self.form()

        for name in (
            "payment_card_title",
            "payment_card_subtitle",
            "bank_payment_notes",
        ):
            self.assertNotIn(name, form.fields)

    def test_ux_omitted_manual_values_preserved(self):
        form = self.form({
            "payment_title_preset": self.title.pk,
            "payment_subtitle_preset": self.subtitle.pk,
            "payment_message_preset": self.message.pk,
        })

        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.profile.refresh_from_db()

        self.assertEqual(
            self.profile.payment_card_title, "Legacy title"
        )
        self.assertEqual(
            self.profile.payment_card_subtitle, "Legacy subtitle"
        )
        self.assertEqual(
            self.profile.bank_payment_notes, "Legacy payment notes"
        )

    def test_ux_all_optional_placeholders(self):
        fields = (
            "bio", "location", "website", "youtube",
            "instagram", "x_url", "tiktok", "telegram",
            "whatsapp", "featured_link_1_label",
            "featured_link_1_url", "featured_link_2_label",
            "featured_link_2_url", "featured_link_3_label",
            "featured_link_3_url",
        )

        for language, expected in (
            ("en", "Optional"),
            ("es", "Opcional"),
            ("pt", "Opcional"),
        ):
            with override(language):
                form = self.form()

                for name in fields:
                    with self.subTest(
                        language=language, field=name
                    ):
                        self.assertEqual(
                            str(form.fields[name].widget.attrs[
                                "placeholder"
                            ]),
                            expected,
                        )

    def test_ux_payment_group_and_controls(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)
        self.client.cookies[
            settings.LANGUAGE_COOKIE_NAME
        ] = "en"

        response = self.client.get(reverse("edit_profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Payment QR Settings")
        self.assertContains(
            response, 'class="profile-payment-settings"'
        )
        self.assertContains(
            response, "at least 200 FANZ credits"
        )

        for name in (
            "bank_qr_image",
            "payment_title_preset",
            "payment_subtitle_preset",
            "payment_message_preset",
        ):
            self.assertContains(response, f'name="{name}"')

        for name in (
            "payment_card_title",
            "payment_card_subtitle",
            "bank_payment_notes",
        ):
            self.assertNotContains(response, f'name="{name}"')

        html = response.content.decode()
        start = html.index(
            '<fieldset class="profile-payment-settings">'
        )
        end = html.index("</fieldset>", start)
        group = html[start:end]

        for name in (
            "bank_qr_image",
            "payment_title_preset",
            "payment_subtitle_preset",
            "payment_message_preset",
        ):
            self.assertIn(f'name="{name}"', group)

    def test_ux_below_threshold_editing_remains_available(self):
        from django.conf import settings
        from django.urls import reverse

        self.wallet.credits = 199
        self.wallet.save(update_fields=["credits"])

        self.client.force_login(self.user)
        self.client.cookies[
            settings.LANGUAGE_COOKIE_NAME
        ] = "en"

        response = self.client.get(reverse("edit_profile"))

        self.assertContains(
            response,
            "Public payment card hidden — minimum 200 credits required.",
        )

        self.assertContains(
            response, 'name="payment_title_preset"'
        )

        response = self.client.post(
            reverse("edit_profile"),
            {
                "tos_accepted": "on",
                "payment_title_preset": self.title.pk,
            },
        )

        self.assertEqual(response.status_code, 302)

        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.payment_title_preset_id,
            self.title.pk,
        )

    def test_ux_public_card_credit_boundary(self):
        self.select_presets()

        for balance, visible in (
            (199, False),
            (200, True),
            (201, True),
            (299, True),
            (300, True),
            (301, True),
        ):
            with self.subTest(balance=balance):
                self.wallet.credits = balance
                self.wallet.save(update_fields=["credits"])

                response = self.client.get(
                    "/QRFixture/", {"lang": "en"}
                )

                self.assertEqual(response.status_code, 200)

                self.assertEqual(
                    'class="payment-notes"' in response.content.decode(), visible
                )
                if visible:
                    self.assertContains(
                        response, 'class="payment-qr-image"'
                    )
                else:
                    self.assertNotContains(
                        response, 'class="payment-qr-image"'
                    )

    def test_ux_missing_qr_image_status(self):
        from django.conf import settings
        from django.urls import reverse

        self.profile.bank_qr_image = ""
        self.profile.save(update_fields=["bank_qr_image"])

        self.client.force_login(self.user)
        self.client.cookies[
            settings.LANGUAGE_COOKIE_NAME
        ] = "en"

        response = self.client.get(reverse("edit_profile"))

        self.assertContains(
            response,
            "Add a QR image to display your payment card.",
        )

        response = self.client.get(
            "/QRFixture/", {"lang": "en"}
        )

        self.assertNotContains(
            response, 'class="payment-qr-image"'
        )

    def test_200_unlocks_payment_card_without_unlocking_sui(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        for amount in (200, 299, 300, 301, 499, 500):
            with self.subTest(amount=amount):
                self.wallet.credits = amount
                self.wallet.save(update_fields=["credits"])
                response = self.client.get(reverse("edit_profile"))
                self.assertTrue(response.context["payment_qr_eligible"])
                self.assertEqual(response.context["sui_wallet_unlocked"], amount >= 300)
                self.assertEqual(
                    "sui_address" in response.context["form"].fields, amount >= 300
                )
                self.assertContains(response, "Public payment card enabled.")
                self.assertNotContains(response, "Public payment card hidden")

    def test_saved_instructions_follow_creator_balance_and_require_an_image(self):
        for amount, image, visible in (
            (199, "payment_qr/test.png", False),
            (200, "payment_qr/test.png", True),
            (200, "", False),
        ):
            with self.subTest(amount=amount, image=image):
                self.wallet.credits = amount
                self.wallet.save(update_fields=["credits"])
                self.profile.bank_qr_image = image
                self.profile.save(update_fields=["bank_qr_image"])
                response = self.client.get("/QRFixture/", {"lang": "en"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual("Legacy payment notes" in response.content.decode(), visible)

    def test_ux_enabled_status(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)
        self.client.cookies[
            settings.LANGUAGE_COOKIE_NAME
        ] = "en"

        response = self.client.get(reverse("edit_profile"))

        self.assertContains(
            response, "Public payment card enabled."
        )

    def test_unlocked_sui_notice_and_qr_minimum_in_all_languages(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)
        self.wallet.credits = 300
        self.wallet.save(update_fields=["credits"])
        for language, qr, notice in (
            ("en", "200 FANZ credits", "You need at least 300 FANZ credits to add or edit"),
            ("es", "200 créditos FANZ", "Necesitas al menos 300 créditos FANZ para añadir o editar"),
            ("pt", "200 créditos FANZ", "Você precisa de pelo menos 300 créditos FANZ para adicionar ou editar"),
        ):
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse("edit_profile"))
                self.assertContains(response, qr)
                self.assertContains(response, notice, count=1)
                self.assertContains(response, 'name="sui_address"')
                self.assertContains(response, 'aria-describedby="id_sui_address_minimum id_sui_address_helptext"')
                self.assertContains(response, 'id="id_sui_address_helptext"')
                html = response.content.decode()
                self.assertLess(html.index('for="id_sui_address"'), html.index(notice))
                self.assertLess(html.index(notice), html.index('name="sui_address"'))
                self.assertNotContains(response, "500 FANZ credits" if language == "en" else "500 créditos FANZ")

    def test_ux_localized_payment_section(self):
        from django.conf import settings
        from django.urls import reverse

        self.client.force_login(self.user)

        self.wallet.credits = 200
        self.wallet.save(update_fields=["credits"])

        for language, heading in (
            ("en", "Payment QR Settings"),
            ("es", "Configuración de pagos QR"),
            ("pt", "Configurações de pagamento QR"),
        ):
            with self.subTest(language=language):
                self.client.cookies[
                    settings.LANGUAGE_COOKIE_NAME
                ] = language

                response = self.client.get(
                    reverse("edit_profile")
                )

                self.assertContains(response, heading)
                self.assertContains(
                    response, "300 FANZ credits" if language == "en" else "300 créditos FANZ"
                )
                self.assertNotContains(response, 'name="sui_address"')
                self.assertContains(response, "200 FANZ credits" if language == "en" else "200 créditos FANZ")

    def test_ux_legacy_translation_data_preserved(self):
        translation = UserProfileTranslation.objects.create(
            profile=self.profile,
            language="es",
            payment_card_title="Titulo manual",
            payment_card_subtitle="Subtitulo manual",
            bank_payment_notes="Notas manuales",
        )

        form = self.form({
            "payment_title_preset": self.title.pk,
            "payment_subtitle_preset": self.subtitle.pk,
            "payment_message_preset": self.message.pk,
        })

        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        translation.refresh_from_db()

        self.assertEqual(
            translation.payment_card_title, "Titulo manual"
        )
        self.assertEqual(
            translation.payment_card_subtitle, "Subtitulo manual"
        )
        self.assertEqual(
            translation.bank_payment_notes, "Notas manuales"
        )
