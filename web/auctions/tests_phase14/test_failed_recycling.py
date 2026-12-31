from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from auctions.models import (
    AutoPostPublicationBillingReceipt,
    ScheduledPublication,
)

from auctions.ai_services.legacy_publication_reservation import (
    reserve_ai_publication,
)

from auctions.tests_phase14.test_recycling_integration import (
    RecyclingIntegrationTests,
)


class FailedRecyclingTests(RecyclingIntegrationTests):

    def failed_cycle(self, minutes_ago=61):
        first = self.seed_paid_post()

        self.generate()

        failed = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        ScheduledPublication.objects.filter(
            pk=failed.pk
        ).update(
            status=ScheduledPublication.STATUS_FAILED,
            last_error="Synthetic transient failure",
            updated_at=timezone.now() - timedelta(
                minutes=minutes_ago
            ),
        )

        failed.refresh_from_db()

        return first, failed

    def test_recent_failure_does_not_retry_immediately(self):
        first, failed = self.failed_cycle(minutes_ago=1)

        self.generate()

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )

        self.assert_payments(1)

    def test_mature_failure_retries_and_charges_once(self):
        first, failed = self.failed_cycle()

        self.generate()

        retry = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            retry.publication_key,
            failed.publication_key + f":retry:{failed.pk}",
        )

        self.assertEqual(
            retry.source_path,
            first.source_path,
        )

        self.generate()

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).count(),
            1,
        )

        ScheduledPublication.objects.filter(
            pk=first.pk
        ).update(
            published_at=timezone.now() - timedelta(hours=25)
        )

        ScheduledPublication.objects.filter(
            pk=retry.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )

        retry.refresh_from_db()

        self.publish(retry)

        self.assertEqual(
            retry.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        failed.refresh_from_db()

        self.assertEqual(
            failed.status,
            ScheduledPublication.STATUS_FAILED,
        )

        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.filter(
                publication=failed
            ).exists()
        )

        self.assert_balances(90, 1010)
        self.assert_payments(2)

    def test_failed_row_with_receipt_blocks_replacement(self):
        first, failed = self.failed_cycle()

        # Deliberately inconsistent synthetic state:
        # a failed row already carries a payment receipt.
        AutoPostPublicationBillingReceipt.objects.filter(
            publication=first
        ).update(publication=failed)

        self.generate()

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )

        self.assert_payments(1)

    def test_failed_row_with_publication_timestamp_blocks_retry(self):
        first, failed = self.failed_cycle()

        ScheduledPublication.objects.filter(
            pk=failed.pk
        ).update(
            published_at=timezone.now() - timedelta(hours=2)
        )

        self.generate()

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )

        self.assert_payments(1)

    def test_stale_retry_identity_rejected(self):
        first, failed = self.failed_cycle()

        item = reserve_ai_publication(
            creator=self.creator,
            publication_key=failed.publication_key,
            source_path=failed.source_path,
            scheduled_for=timezone.now() + timedelta(days=2),
            title="Synthetic stale retry",
            content="Synthetic stale retry",
            expected_paid_anchor_id=first.pk,
        )

        self.assertIsNone(item)
        self.assert_payments(1)

    def test_multiple_failed_attempts_can_continue(self):
        first, failed = self.failed_cycle()

        for index in range(3):

            self.generate()

            retry = ScheduledPublication.objects.get(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            )

            self.assertEqual(
                retry.publication_key,
                f"ai:recycle:v1:{self.creator.pk}:{first.pk}"
                f":retry:{failed.pk}",
            )

            ScheduledPublication.objects.filter(
                pk=retry.pk
            ).update(
                status=ScheduledPublication.STATUS_FAILED,
                updated_at=timezone.now() - timedelta(minutes=61),
                last_error="Synthetic retry failure",
            )

            retry.refresh_from_db()
            failed = retry

        self.generate()

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).count(),
            1,
        )

        self.assert_payments(1)

    def test_billing_authorization_restored_after_failure(self):
        first = self.seed_paid_post()

        self.generate()

        item = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        ScheduledPublication.objects.filter(
            pk=item.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )

        item.refresh_from_db()

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED":
                    "false",
            },
        ):
            with self.assertRaises(RuntimeError):
                self.publish(item)

        item.refresh_from_db()

        self.assertEqual(
            item.status,
            ScheduledPublication.STATUS_FAILED,
        )

        self.assert_payments(1)

        ScheduledPublication.objects.filter(
            pk=item.pk
        ).update(
            updated_at=timezone.now() - timedelta(minutes=61)
        )

        # Billing authorization is restored by patch.dict.
        self.generate()

        retry = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertNotEqual(
            retry.publication_key,
            item.publication_key,
        )

        self.assert_payments(1)
