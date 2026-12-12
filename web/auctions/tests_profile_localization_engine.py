from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from auctions.models import UserProfile, UserProfileTranslation
from auctions.profile_localization import localize_public_profile


class ProfileLocalizationEngineTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="localizationcreator"
        )

        self.profile, _ = UserProfile.objects.get_or_create(
            user=self.user
        )

        self.profile.display_name = "KYRA — Dark Techno DJ"
        self.profile.bio = "Electronic music creator."
        self.profile.payment_card_title = "Support My Work"
        self.profile.payment_card_subtitle = "Buy Me a Coffee"
        self.profile.save()

    @staticmethod
    def fake_translate(text, *, target_language, **kwargs):
        return f"{target_language}: {text}"

    def localize(self):
        with patch(
            "auctions.profile_localization.translate_profile_text",
            side_effect=self.fake_translate,
        ):
            return localize_public_profile(
                self.profile,
                provider=object(),
            )

    def translation(self, language="es"):
        return UserProfileTranslation.objects.get(
            profile=self.profile,
            language=language,
        )

    def test_all_four_fields_localized(self):
        self.localize()

        for language in ("en", "es", "pt"):
            row = self.translation(language)

            for field in (
                "display_name",
                "bio",
                "payment_card_title",
                "payment_card_subtitle",
            ):
                self.assertEqual(
                    getattr(row, field),
                    f"{language}: {getattr(self.profile, field)}",
                )

            self.assertEqual(
                len(row.ai_source_fingerprints), 4
            )

    def test_unchanged_profile_is_idempotent(self):
        self.localize()
        self.assertEqual(self.localize(), [])

    def test_ai_translation_refresh(self):
        self.localize()

        self.profile.display_name = "KYRA — Music Producer"
        self.profile.save(update_fields=["display_name"])

        self.localize()

        self.assertEqual(
            self.translation().display_name,
            "es: KYRA — Music Producer",
        )

    def test_manual_translation_preserved(self):
        UserProfileTranslation.objects.create(
            profile=self.profile,
            language="es",
            display_name="KYRA — DJ de Techno Oscuro",
        )

        self.localize()

        self.assertEqual(
            self.translation().display_name,
            "KYRA — DJ de Techno Oscuro",
        )

    def test_cleared_source_removes_ai_translation(self):
        self.localize()

        self.profile.payment_card_title = ""
        self.profile.save(
            update_fields=["payment_card_title"]
        )

        self.localize()

        self.assertEqual(
            self.translation().payment_card_title, ""
        )

    def test_payment_instructions_untouched(self):
        row = UserProfileTranslation.objects.create(
            profile=self.profile,
            language="es",
            bank_payment_notes="Manual payment instructions",
        )

        self.localize()
        row.refresh_from_db()

        self.assertEqual(
            row.bank_payment_notes,
            "Manual payment instructions",
        )

    def test_account_identity_unchanged(self):
        self.localize()
        self.user.refresh_from_db()

        self.assertEqual(
            self.user.username,
            "localizationcreator",
        )
