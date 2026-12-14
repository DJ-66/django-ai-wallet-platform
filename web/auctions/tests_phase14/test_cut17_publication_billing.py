"""CUT-17 commercial publication acceptance tests."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from auctions.models import (
    AutoPostPublicationBillingReceipt,
    BidWallet,
    CreatorPublishingAttempt,
    FeedPost,
    FounderAccount,
    ScheduledPublication,
    WalletTransaction,
)

from auctions.ai_services.autopost_publication_billing import (
    record_publication_fee,
)

from auctions.tests_phase14.test_scheduled_publications import (
    write_jpeg,
)


User = get_user_model()


class Cut17PublicationBillingTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.creator = User.objects.create_user(
            username="cut17standard"
        )

        cls.platform = User.objects.get_or_create(
            username="platform"
        )[0]

        cls.customer_wallet = BidWallet.objects.get_or_create(
            user=cls.creator
        )[0]

        cls.platform_wallet = BidWallet.objects.get_or_create(
            user=cls.platform
        )[0]

        BidWallet.objects.filter(
            pk=cls.customer_wallet.pk
        ).update(credits=100)

        BidWallet.objects.filter(
            pk=cls.platform_wallet.pk
        ).update(credits=1000)

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)

        pilot_ids = [self.creator.pk] + list(
            range(1000000, 1000045)
        )

        environment = patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "true",
                "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS": json.dumps(
                    pilot_ids
                ),
            },
        )

        environment.start()
        self.addCleanup(environment.stop)

    def make_publication(self, key, image=True):
        relative = f"{key}.jpg"

        if image:
            write_jpeg(self.root / relative)

        return ScheduledPublication.objects.create(
            creator=self.creator,
            publication_key=f"ai:cut17:{key}",
            source_path=relative,
            title="CUT17 acceptance",
            content="Commercial acceptance publication",
            scheduled_for=timezone.now() - timedelta(minutes=1),
            status=ScheduledPublication.STATUS_QUEUED,
        )

    def publish(self, publication):
        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
            publication_id=publication.pk,
        )
        publication.refresh_from_db()

    def assert_balances(self, customer, platform):
        self.customer_wallet.refresh_from_db()
        self.platform_wallet.refresh_from_db()

        self.assertEqual(
            self.customer_wallet.credits, customer
        )
        self.assertEqual(
            self.platform_wallet.credits, platform
        )

    def assert_payments(self, count):
        self.assertEqual(
            WalletTransaction.objects.filter(
                transaction_type="autopost_publication"
            ).count(),
            count,
        )

        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.count(),
            count,
        )

    def test_standard_publication_charges_five(self):
        publication = self.make_publication("standard")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

        receipt = AutoPostPublicationBillingReceipt.objects.get(
            publication=publication
        )

        payment = receipt.payment_transaction

        self.assertEqual(payment.amount, 5)
        self.assertEqual(
            payment.sender_id, self.customer_wallet.pk
        )
        self.assertEqual(
            payment.receiver_id, self.platform_wallet.pk
        )

        self.assertFalse(
            (self.root / publication.source_path).exists()
        )

    def test_receipt_prevents_duplicate_charge(self):
        publication = self.make_publication("duplicate")
        self.publish(publication)

        with transaction.atomic():
            record_publication_fee(publication)
            record_publication_fee(publication)

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_insufficient_funds_defer_without_charge(self):
        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=4)

        publication = self.make_publication("underfunded")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertIsNone(publication.feed_post_id)
        self.assertIsNotNone(publication.billing_retry_at)

        self.assertTrue(
            (self.root / publication.source_path).exists()
        )

        self.assertFalse(
            FeedPost.objects.filter(user=self.creator).exists()
        )

        self.assertFalse(
            CreatorPublishingAttempt.objects.filter(
                publication=publication,
                status=CreatorPublishingAttempt.STATUS_ACTIVE,
            ).exists()
        )

        self.assert_balances(4, 1000)
        self.assert_payments(0)

    def test_replenishment_resumes_publication(self):
        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=0)

        publication = self.make_publication("resume")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=100)

        ScheduledPublication.objects.filter(
            pk=publication.pk
        ).update(
            billing_retry_at=timezone.now() - timedelta(seconds=1)
        )

        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertIsNone(publication.billing_retry_at)
        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_second_publication_respects_24_hours(self):
        first = self.make_publication("first")
        second = self.make_publication("second")

        self.publish(first)
        self.publish(second)

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertGreaterEqual(
            second.scheduled_for,
            first.published_at + timedelta(hours=24),
        )

        self.assertTrue(
            (self.root / second.source_path).exists()
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_billing_disabled_preserves_free_publication(self):
        publication = self.make_publication("disabled")

        with patch.dict(
            "os.environ",
            {"FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "false"},
        ):
            self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)


    def configure_founder(
        self,
        status=FounderAccount.STATUS_OWNED,
        separate_owner=False,
        unowned=False,
    ):
        self.creator.username = "c17a"
        self.creator.save(update_fields=["username"])

        owner = self.creator

        if separate_owner:
            owner = User.objects.create_user(
                username="cut17rootowner"
            )

        return FounderAccount.objects.create(
            handle="c17a",
            current_account=self.creator,
            owner_root=None if unowned else owner,
            status=status,
        )

    def test_owned_founder_charges_three(self):
        self.configure_founder()

        publication = self.make_publication("founder-owned")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(97, 1003)
        self.assert_payments(1)

        receipt = AutoPostPublicationBillingReceipt.objects.get(
            publication=publication
        )
        self.assertEqual(receipt.payment_transaction.amount, 3)

    def test_listed_founder_charges_three(self):
        self.configure_founder(
            status=FounderAccount.STATUS_LISTED
        )

        publication = self.make_publication("founder-listed")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(97, 1003)
        self.assert_payments(1)

    def test_separate_root_owner_founder_charges_three(self):
        self.configure_founder(separate_owner=True)

        publication = self.make_publication("founder-controlled")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(97, 1003)
        self.assert_payments(1)

    def test_short_username_without_founder_charges_five(self):
        self.creator.username = "c17b"
        self.creator.save(update_fields=["username"])

        publication = self.make_publication("short-standard")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_unowned_founder_charges_five(self):
        self.configure_founder(unowned=True)

        publication = self.make_publication("founder-unowned")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_root_owner_standard_account_charges_five(self):
        controlled = User.objects.create_user(
            username="c17c"
        )

        FounderAccount.objects.create(
            handle="c17c",
            current_account=controlled,
            owner_root=self.creator,
            status=FounderAccount.STATUS_OWNED,
        )

        publication = self.make_publication("root-standard")
        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_missing_source_never_charges(self):
        publication = self.make_publication(
            "missing-source",
            image=False,
        )

        with self.assertRaises(Exception):
            self.publish(publication)

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_FAILED,
        )

        self.assertIsNone(publication.feed_post_id)
        self.assert_balances(100, 1000)
        self.assert_payments(0)

    def test_failure_after_billing_rolls_back_everything(self):
        publication = self.make_publication("billing-rollback")

        def bill_then_fail(locked):
            record_publication_fee(locked)
            raise RuntimeError(
                "CUT17 intentional post-billing rollback"
            )

        with patch(
            "auctions.management.commands."
            "process_scheduled_publications.record_publication_fee",
            side_effect=bill_then_fail,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "CUT17 intentional post-billing rollback",
            ):
                self.publish(publication)

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_FAILED,
        )

        self.assertIsNone(publication.feed_post_id)

        self.assertFalse(
            FeedPost.objects.filter(user=self.creator).exists()
        )

        self.assertTrue(
            (self.root / publication.source_path).exists()
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)


    def test_fifo_newer_request_cannot_overtake(self):
        first = self.make_publication("fifo-first")
        second = self.make_publication("fifo-second")

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )
        self.assertEqual(second.attempt_count, 0)
        self.assert_payments(0)

        self.publish(first)

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )
        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_fifo_underfunded_head_blocks_successor(self):
        first = self.make_publication("poor-first")
        second = self.make_publication("poor-second")

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=4)

        self.publish(first)
        self.publish(second)

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_QUEUED,
        )
        self.assertIsNotNone(first.billing_retry_at)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )
        self.assertEqual(second.attempt_count, 0)

        self.assertTrue(
            (self.root / first.source_path).exists()
        )
        self.assertTrue(
            (self.root / second.source_path).exists()
        )

        self.assert_balances(4, 1000)
        self.assert_payments(0)

    def test_normal_polling_resumes_funded_queue_head(self):
        first = self.make_publication("poll-first")
        second = self.make_publication("poll-second")

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=0)

        self.publish(first)

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=100)

        # Retry window has not expired.
        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
        )

        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_QUEUED,
        )
        self.assertEqual(second.attempt_count, 0)
        self.assert_payments(0)

        # Simulate elapsed retry interval.
        ScheduledPublication.objects.filter(
            pk=first.pk
        ).update(
            billing_retry_at=timezone.now() - timedelta(seconds=1)
        )

        # Normal polling, without forcing a publication ID.
        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
        )

        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )
        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_failed_queue_head_does_not_block_successor(self):
        first = self.make_publication(
            "failed-head",
            image=False,
        )
        second = self.make_publication("valid-successor")

        with self.assertRaises(Exception):
            self.publish(first)

        first.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_FAILED,
        )

        self.assert_payments(0)

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_underfunded_creator_does_not_block_other_creator(self):
        first = self.make_publication("blocked-creator")
        successor = self.make_publication("blocked-successor")

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=0)

        other = User.objects.create_user(
            username="cut17fundedother"
        )

        other_wallet = BidWallet.objects.get_or_create(
            user=other
        )[0]

        BidWallet.objects.filter(
            pk=other_wallet.pk
        ).update(credits=100)

        other_publication = self.make_publication("funded-other")
        other_publication.creator = other
        other_publication.save(update_fields=["creator"])

        pilot_ids = [
            self.creator.pk,
            other.pk,
        ] + list(range(1000000, 1000044))

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS":
                    json.dumps(pilot_ids)
            },
        ):
            self.publish(first)

            call_command(
                "process_scheduled_publications",
                source_root=str(self.root),
            )

        first.refresh_from_db()
        successor.refresh_from_db()
        other_publication.refresh_from_db()
        other_wallet.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(successor.attempt_count, 0)

        self.assertEqual(
            other_publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(other_wallet.credits, 95)
        self.assert_balances(0, 1005)
        self.assert_payments(1)


    def claim_for_recovery(self, publication, expired=True):
        from auctions.management.commands.process_scheduled_publications import (
            Command,
        )

        claim = Command()._claim_next(
            publication_id=publication.pk
        )

        self.assertIsNotNone(claim)

        publication_id, attempt_id, token = claim

        self.assertEqual(publication_id, publication.pk)

        if expired:
            CreatorPublishingAttempt.objects.filter(
                pk=attempt_id
            ).update(
                lease_expires_at=(
                    timezone.now() - timedelta(seconds=1)
                )
            )

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHING,
        )

        return attempt_id, token

    def test_expired_attempt_recovers_and_bills_once(self):
        publication = self.make_publication("expired-recovery")

        attempt_id, token = self.claim_for_recovery(
            publication
        )

        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
        )

        publication.refresh_from_db()

        old_attempt = CreatorPublishingAttempt.objects.get(
            pk=attempt_id
        )

        self.assertEqual(
            old_attempt.status,
            CreatorPublishingAttempt.STATUS_ABANDONED,
        )

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            CreatorPublishingAttempt.objects.filter(
                publication=publication,
                status=CreatorPublishingAttempt.STATUS_COMPLETED,
            ).count(),
            1,
        )

        self.assertEqual(
            FeedPost.objects.filter(user=self.creator).count(),
            1,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_live_attempt_is_not_recovered(self):
        publication = self.make_publication("live-attempt")

        attempt_id, token = self.claim_for_recovery(
            publication,
            expired=False,
        )

        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
        )

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHING,
        )

        self.assertEqual(
            CreatorPublishingAttempt.objects.get(
                pk=attempt_id
            ).status,
            CreatorPublishingAttempt.STATUS_ACTIVE,
        )

        self.assertTrue(
            (self.root / publication.source_path).exists()
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)

    def test_recovered_queue_head_preserves_fifo(self):
        first = self.make_publication("recovery-first")
        second = self.make_publication("recovery-second")

        self.claim_for_recovery(first)

        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
        )

        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(second.attempt_count, 0)

        self.assertTrue(
            (self.root / second.source_path).exists()
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_recovered_attempt_rejects_old_token(self):
        from auctions.ai_services.creator_publishing_attempts import (
            validate_locked_publishing_attempt,
            verify_publishing_attempt,
        )

        from auctions.management.commands.process_scheduled_publications import (
            Command,
        )

        publication = self.make_publication("old-token")
        attempt_id, token = self.claim_for_recovery(publication)

        replacement = Command()._claim_next(
            publication_id=publication.pk
        )

        self.assertIsNotNone(replacement)
        self.assertNotEqual(replacement[1], attempt_id)

        self.assertFalse(
            verify_publishing_attempt(attempt_id, token)
        )

        with transaction.atomic():
            locked = (
                ScheduledPublication.objects
                .select_for_update()
                .get(pk=publication.pk)
            )

            with self.assertRaisesRegex(
                RuntimeError,
                "ownership mismatch",
            ):
                validate_locked_publishing_attempt(
                    locked,
                    attempt_id,
                    token,
                )

        self.assert_payments(0)

    def test_billing_disabled_does_not_recover_attempt(self):
        publication = self.make_publication("disabled-recovery")
        attempt_id, token = self.claim_for_recovery(publication)

        with patch.dict(
            "os.environ",
            {"FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "false"},
        ):
            call_command(
                "process_scheduled_publications",
                source_root=str(self.root),
            )

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHING,
        )

        self.assertEqual(
            CreatorPublishingAttempt.objects.get(
                pk=attempt_id
            ).status,
            CreatorPublishingAttempt.STATUS_ACTIVE,
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)

    def test_dry_run_does_not_recover_expired_attempt(self):
        publication = self.make_publication("dry-recovery")
        attempt_id, token = self.claim_for_recovery(publication)

        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
            dry_run=True,
        )

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHING,
        )

        self.assertEqual(
            CreatorPublishingAttempt.objects.get(
                pk=attempt_id
            ).status,
            CreatorPublishingAttempt.STATUS_ACTIVE,
        )

        self.assertTrue(
            (self.root / publication.source_path).exists()
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)
