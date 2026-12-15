"""Diagnostic coverage tests for profile localization failures.

Uses assertLogs to verify safe logging of validation errors without
exposing sensitive profile or financial content.
"""

from unittest.mock import patch, MagicMock

from django.contrib.auth import get_user_model
from django.test import TestCase

from auctions.models import UserProfile
from auctions.profile_localization import localize_public_profile, PostLocalizationError


class ProfileLocalizationDiagnosticTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="diagnosticcreator"
        )

        self.profile, _ = (
            UserProfile.objects.get_or_create(user=self.user)
        )

        self.profile.display_name = "Secure DJ"
        self.profile.bio = "Testing localization diagnostics."
        self.profile.payment_card_title = "Pay with Crypto"
        # Sensitive data intended to be filtered out of logs
        self.profile.payment_card_subtitle = "Wallet: 1A2B3C4D5E"
        self.profile.save()

    def _get_log_for_category(self, cm, expected_category):
        """Helper to find the log record containing both diagnostics and the category."""
        for record in cm.records:
            msg = record.message
            if "lang=es" in msg and "field=payment_card_title" in msg and expected_category in msg:
                return msg
        return None

    def test_placeholder_multiplicity_logs_correct_category(self):
        """Verify that placeholder multiplicity errors are logged safely."""
        error_msg = (
            "Profile translation changed protected placeholder multiplicity. "
            "Wallet: 1A2B3C4D5E"
        )

        # Side effect succeeds for non-Spanish to reach the Spanish processing stage
        def side_effect(text, *, target_language, **kwargs):
            if target_language == 'es':
                raise PostLocalizationError(error_msg)
            return "Mocked result"

        with self.assertLogs("auctions.profile_localization", "WARNING") as cm:
            with self.assertRaises(PostLocalizationError):
                with patch(
                    "auctions.profile_localization.translate_profile_text",
                    side_effect=side_effect
                ):
                    localize_public_profile(self.profile, provider=MagicMock())

        # 1. Assert that language, field and category occur together in the same log record.
        combined_log = self._get_log_for_category(cm, "PROTECTED_PLACEHOLDER_MULTIPLICITY")
        self.assertIsNotNone(combined_log,
                             "Logs did not contain a record with lang=es, field=payment_card_title and the expected category.")

        # 2. Assert that wallet identifier is independently absent from all captured logs.
        for record in cm.records:
            self.assertNotIn("1A2B3C4D5E", record.message,
                             "Sensitive wallet identifier leaked into diagnostic logs.")

    def test_fanZ_brand_failure_logs_safe_category(self):
        """Ensure FANZ brand preservation failures are logged safely."""
        error_msg = "Profile translation changed FANZ brand identity."

        def side_effect(text, *, target_language, **kwargs):
            if target_language == 'es':
                raise PostLocalizationError(error_msg)
            return "Mocked result"

        with self.assertLogs("auctions.profile_localization", "WARNING") as cm:
            with self.assertRaises(PostLocalizationError):
                with patch(
                    "auctions.profile_localization.translate_profile_text",
                    side_effect=side_effect
                ):
                    localize_public_profile(self.profile, provider=MagicMock())

        combined_log = self._get_log_for_category(cm, "FANZ_BRAND_IDENTITY_CHANGED")
        self.assertIsNotNone(combined_log,
                             "Logs did not contain a record with lang=es, field=payment_card_title and the expected category.")

        for record in cm.records:
            self.assertNotIn("1A2B3C4D5E", record.message)

    def test_field_length_violation_logs_safe_category(self):
        """Ensure length limit violations are logged safely."""
        error_msg = "Localized profile field exceeds its length limit."

        def side_effect(text, *, target_language, **kwargs):
            if target_language == 'es':
                raise PostLocalizationError(error_msg)
            return "Mocked result"

        with self.assertLogs("auctions.profile_localization", "WARNING") as cm:
            with self.assertRaises(PostLocalizationError):
                with patch(
                    "auctions.profile_localization.translate_profile_text",
                    side_effect=side_effect
                ):
                    localize_public_profile(self.profile, provider=MagicMock())

        combined_log = self._get_log_for_category(cm, "FIELD_LENGTH_VIOLATION")
        self.assertIsNotNone(combined_log,
                             "Logs did not contain a record with lang=es, field=payment_card_title and the expected category.")

        for record in cm.records:
            self.assertNotIn("1A2B3C4D5E", record.message)
