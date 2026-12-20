from datetime import timedelta
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone

from auctions.ai_services.autopost_finalization import (
    publish_ready_autopost,
)
from auctions.ai_services.autopost_public_scheduler import (
    schedule_public_autoposts,
    finalize_one_public_autopost,
    recover_unavailable_public_media,
)
from auctions.models import (
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    PlatformMediaAsset,
)
from auctions import tests_autopost_public_payments as fixtures


class PublicAutoPostSchedulerTests(TestCase):

    setUp = fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = fixtures.PublicAutoPostPaymentTests.make_publication
    assert_balances = fixtures.PublicAutoPostPaymentTests.assert_balances

    def allow_recheck(self):
        self.config.public_next_check_at = (
            timezone.now() - timedelta(seconds=1)
        )
        self.config.save(update_fields=["public_next_check_at"])

    def test_authorized_customer_automatically_receives_first_reservation(self):
        self.publication.delete()

        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 1)

        publication = AutoPostPublication.objects.get(
            configuration=self.config
        )

        self.assertEqual(publication.status, "reserved")
        self.assertEqual(publication.billing_mode, "pay_per_post")
        self.assert_balances(20, 0)

    def test_scheduler_does_not_duplicate_pending_publication(self):
        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 0)

        self.assertEqual(
            AutoPostPublication.objects.filter(
                configuration=self.config
            ).count(),
            1,
        )

    def test_insufficient_credits_wait_then_resume(self):
        self.publication.delete()

        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 0)
        self.assertEqual(result["waiting"], 1)

        self.config.refresh_from_db()

        self.assertEqual(
            self.config.public_last_error,
            "insufficient_credits",
        )

        self.assertIsNotNone(self.config.public_next_check_at)

        self.wallet.credits = 10
        self.wallet.save(update_fields=["credits"])

        self.allow_recheck()

        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 1)
        self.assert_balances(10, 0)

    def test_successful_publication_schedules_next_day(self):
        self.config.next_sequence = 2
        self.config.save(update_fields=["next_sequence"])

        publish_ready_autopost(self.publication.pk)

        self.publication.refresh_from_db()

        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 1)

        next_publication = AutoPostPublication.objects.get(
            configuration=self.config,
            sequence_number=2,
        )

        self.assertGreaterEqual(
            next_publication.scheduled_for,
            self.publication.published_at + timedelta(hours=24),
        )

        self.assertEqual(
            next_publication.media_asset_id,
            self.asset.pk,
        )

        self.assert_balances(15, 5)

    def test_finalization_waits_for_customer_to_replenish(self):
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        result = finalize_one_public_autopost()

        self.assertEqual(result["status"], "waiting")

        self.publication.refresh_from_db()
        self.assertEqual(self.publication.status, "ready")

        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.filter(
                public_publication=self.publication
            ).exists()
        )

        self.wallet.credits = 10
        self.wallet.save(update_fields=["credits"])

        self.publication.next_retry_at = (
            timezone.now() - timedelta(seconds=1)
        )
        self.publication.save(update_fields=["next_retry_at"])

        result = finalize_one_public_autopost()

        self.assertEqual(result["status"], "published")
        self.assert_balances(5, 5)

        self.publication.refresh_from_db()
        self.assertEqual(self.publication.last_error, "")

    def test_unavailable_media_is_replaced_without_charge(self):
        self.config.next_sequence = 2
        self.config.save(update_fields=["next_sequence"])

        self.asset.is_active = False
        self.asset.save(update_fields=["is_active"])

        with self.asset.image.open("rb") as image:
            raw = image.read()

        replacement = PlatformMediaAsset.objects.create(
            account=self.user,
            sha256="a" * 64,
        )

        replacement.image.save(
            "replacement.jpg",
            ContentFile(raw),
            save=True,
        )

        result = recover_unavailable_public_media()

        self.assertEqual(result["abandoned"], 1)

        self.publication.refresh_from_db()
        self.assertEqual(self.publication.status, "failed")
        self.assertIsNone(self.publication.next_retry_at)

        result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 1)

        next_publication = AutoPostPublication.objects.get(
            configuration=self.config,
            sequence_number=2,
        )

        self.assertEqual(
            next_publication.media_asset_id,
            replacement.pk,
        )

        self.assertTrue(
            self.asset.image.storage.exists(self.asset.image.name)
        )

        self.assert_balances(20, 0)

    def test_legacy_account_is_not_enrolled_automatically(self):
        self.publication.delete()

        with patch(
            "auctions.ai_services.autopost_public_policy."
            "legacy_creator_accounts",
            return_value={self.user.username.casefold()},
        ):
            result = schedule_public_autoposts()

        self.assertEqual(result["reserved"], 0)
        self.assert_balances(20, 0)

    def test_invalid_batch_limit_rejected(self):
        for limit in (0, 101, True):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    schedule_public_autoposts(limit=limit)
