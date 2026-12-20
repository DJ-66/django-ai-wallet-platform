"""Public AutoPoster enrollment and consent regressions."""

import json
import os

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from auctions.models import (
    AutoPostConfiguration,
    AutoPostEntitlement,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    BidWallet,
    ScheduledPublication,
    WalletTransaction,
)

from auctions.ai_services.autopost_public_enrollment import (
    enroll_public_autopost,
    pause_public_autopost,
)


class PublicEnrollmentTests(TestCase):

    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED": "true",
            "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "false",
            "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS": "",
        })

        self.environment.start()
        self.addCleanup(self.environment.stop)

        self.account = get_user_model().objects.create_user(
            username="public_autoposter_enrollment_test",
            is_active=True,
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.account,
        )

        self.wallet.credits = 50
        self.wallet.save(update_fields=["credits"])

        self.transaction_count = WalletTransaction.objects.count()

        self.tags = [
            "Yoga", "Wellness", "Fitness",
            "Mindfulness", "Balance", "DailyInspiration",
        ]

    def enroll(self, **overrides):
        options = {
            "account_id": self.account.pk,
            "confirmed": True,
            "approved_hashtags": self.tags,
        }

        options.update(overrides)
        return enroll_public_autopost(**options)

    def assert_no_charges(self):
        self.assertEqual(
            WalletTransaction.objects.count(),
            self.transaction_count,
        )
        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.count(),
            0,
        )

    def test_new_customer_enrollment(self):
        config = self.enroll()

        self.assertTrue(config.enabled)
        self.assertEqual(config.personality, "friendly")
        self.assertEqual(config.interval_hours, 24)
        self.assertEqual(config.billing_mode, "pay_per_post")
        self.assertIsNotNone(config.pay_per_post_authorized_at)
        self.assertEqual(config.approved_hashtags, self.tags)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 50)

        self.assertFalse(
            AutoPostEntitlement.objects.filter(
                account=self.account,
            ).exists()
        )

        self.assertEqual(AutoPostPublication.objects.count(), 0)
        self.assert_no_charges()

    def test_enrollment_disabled(self):
        with patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED": "false",
        }):
            with self.assertRaises(ValidationError):
                self.enroll()

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charges()

    def test_explicit_consent_required(self):
        for value in (False, None, "yes", 1):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.enroll(confirmed=value)

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charges()

    def test_inactive_customer_rejected(self):
        self.account.is_active = False
        self.account.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            self.enroll()

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)

    def test_legacy_manifest_creator_rejected(self):
        with patch(
            "auctions.ai_services.autopost_public_enrollment."
            "legacy_creator_accounts",
            return_value={self.account.username.casefold()},
        ):
            with self.assertRaises(ValidationError):
                self.enroll()

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)

    def test_legacy_billing_account_rejected(self):
        approved = [self.account.pk] + list(
            range(1_000_000, 1_000_045)
        )

        with patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "true",
            "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS": json.dumps(approved),
        }):
            with self.assertRaises(ValidationError):
                self.enroll()

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charges()

    def test_pending_legacy_queue_rejected(self):
        publication = ScheduledPublication.objects.create(
            creator=self.account,
            publication_key="ai:enrollment-test:legacy",
            scheduled_for=timezone.now(),
            status=ScheduledPublication.STATUS_QUEUED,
        )

        with self.assertRaises(ValidationError):
            self.enroll()

        publication.refresh_from_db()
        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_QUEUED,
        )

    def test_existing_legacy_configuration_preserved(self):
        original = AutoPostConfiguration.objects.create(
            account=self.account,
        )

        with self.assertRaises(ValidationError):
            self.enroll()

        original.refresh_from_db()

        self.assertFalse(original.enabled)
        self.assertEqual(original.billing_mode, "legacy")
        self.assertEqual(original.interval_hours, 36)

    def test_existing_entitlement_rejected(self):
        now = timezone.now()

        AutoPostEntitlement.objects.create(
            account=self.account,
            source=AutoPostEntitlement.SOURCE_PILOT,
            reference="enrollment-test-pilot",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(days=30),
        )

        with self.assertRaises(ValidationError):
            self.enroll()

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)

    def test_invalid_hashtags_rejected(self):
        for tags in (
            [],
            ["Yoga"] * 6,
            ["x" * 51] + self.tags[:5],
            ["Two Words"] + self.tags[:5],
            "Yoga,Fitness",
        ):
            with self.subTest(tags=tags):
                with self.assertRaises(ValidationError):
                    self.enroll(approved_hashtags=tags)

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charges()

    def test_repeat_enrollment_does_not_duplicate(self):
        first = self.enroll()
        authorization = first.pay_per_post_authorized_at

        second = self.enroll()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            second.pay_per_post_authorized_at,
            authorization,
        )

        self.assertEqual(AutoPostConfiguration.objects.count(), 1)
        self.assert_no_charges()

    def test_pause_and_resume(self):
        config = self.enroll()

        self.assertTrue(
            pause_public_autopost(account_id=self.account.pk)
        )

        config.refresh_from_db()

        self.assertFalse(config.enabled)
        self.assertIsNone(config.pay_per_post_authorized_at)
        self.assertIsNone(config.public_next_check_at)

        with self.assertRaises(ValidationError):
            self.enroll(confirmed=False)

        resumed = self.enroll()

        self.assertEqual(resumed.pk, config.pk)
        self.assertTrue(resumed.enabled)
        self.assertIsNotNone(resumed.pay_per_post_authorized_at)
        self.assert_no_charges()

    def test_legacy_configuration_cannot_be_paused(self):
        legacy = AutoPostConfiguration.objects.create(
            account=self.account,
            enabled=True,
        )

        self.assertFalse(
            pause_public_autopost(account_id=self.account.pk)
        )

        legacy.refresh_from_db()
        self.assertTrue(legacy.enabled)

    def test_zero_balance_customer_can_enroll(self):
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        config = self.enroll()
        self.assertTrue(config.enabled)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 0)
        self.assert_no_charges()
