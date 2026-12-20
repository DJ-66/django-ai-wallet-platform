from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import connections, connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from auctions.ai_services.autopost_finalization import (
    publish_ready_autopost,
)
from auctions.ai_services.autopost_processing import (
    claim_autopost,
)
from auctions.ai_services.autopost_reservations import (
    reserve_autopost,
)
from auctions.models import (
    AutoPostEntitlement,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    FeedPost,
)
from auctions import tests_autopost_public_payments as fixtures


class PublicAutoPostQueueTests(TestCase):

    setUp = fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = fixtures.PublicAutoPostPaymentTests.make_publication

    def reserve(self, key):
        return reserve_autopost(
            account_id=self.user.pk,
            request_key=key,
            scheduled_for=timezone.now() + timedelta(hours=1),
        )

    def test_public_reservation_does_not_require_subscription(self):
        self.publication.delete()

        self.assertFalse(
            AutoPostEntitlement.objects.filter(
                account=self.user
            ).exists()
        )

        reserved = self.reserve("first")

        self.assertEqual(reserved.billing_mode, "pay_per_post")
        self.assertEqual(reserved.media_asset_id, self.asset.pk)

    def test_same_request_returns_existing_reservation(self):
        self.publication.delete()

        first = self.reserve("same")
        second = self.reserve("same")

        self.assertEqual(first.pk, second.pk)

    def test_different_request_cannot_add_second_pending_row(self):
        self.publication.delete()

        self.reserve("first")

        with self.assertRaises(ValidationError):
            self.reserve("second")

        self.assertEqual(
            AutoPostPublication.objects.filter(
                configuration=self.config
            ).count(),
            1,
        )

    def test_revoked_public_account_cannot_reserve(self):
        self.publication.delete()

        self.config.pay_per_post_authorized_at = None
        self.config.save(
            update_fields=["pay_per_post_authorized_at"]
        )

        with self.assertRaises(ValidationError):
            self.reserve("revoked")

    def test_public_job_not_claimed_by_legacy_worker(self):
        self.publication.delete()

        reserved = self.reserve("public")

        self.assertIsNone(
            claim_autopost(billing_mode="legacy")
        )

        claimed = claim_autopost(
            billing_mode="pay_per_post"
        )

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed[0], reserved.pk)

    def test_revoked_public_job_cannot_be_claimed(self):
        self.publication.delete()

        self.reserve("public")

        self.config.pay_per_post_authorized_at = None
        self.config.save(
            update_fields=["pay_per_post_authorized_at"]
        )

        self.assertIsNone(
            claim_autopost(billing_mode="pay_per_post")
        )


class PublicAutoPostConcurrencyTests(TransactionTestCase):

    setUp = fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = fixtures.PublicAutoPostPaymentTests.make_publication
    assert_balances = fixtures.PublicAutoPostPaymentTests.assert_balances

    def execute_two(self, operation):
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row locking")

        barrier = Barrier(2)

        def execute(index):
            try:
                barrier.wait(timeout=10)
                return operation(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(execute, index)
                for index in range(2)
            ]

            return [
                future.result(timeout=30)
                for future in futures
            ]

    def test_simultaneous_reservations_create_only_one_pending_row(self):
        self.publication.delete()

        account_id = self.user.pk
        scheduled = timezone.now() + timedelta(hours=1)

        def reserve(index):
            try:
                result = reserve_autopost(
                    account_id=account_id,
                    request_key=f"concurrent-{index}",
                    scheduled_for=scheduled,
                )
                return result.pk
            except ValidationError:
                return None

        results = self.execute_two(reserve)

        self.assertEqual(
            sum(result is not None for result in results),
            1,
        )

        self.assertEqual(
            AutoPostPublication.objects.filter(
                configuration=self.config
            ).count(),
            1,
        )

    def test_simultaneous_finalization_charges_exactly_once(self):
        publication_id = self.publication.pk

        def publish(index):
            return publish_ready_autopost(publication_id).pk

        results = self.execute_two(publish)

        self.assertEqual(results[0], results[1])

        self.assertEqual(
            FeedPost.objects.filter(user=self.user).count(),
            1,
        )

        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.filter(
                public_publication_id=publication_id
            ).count(),
            1,
        )

        self.assert_balances(15, 5)

    def test_two_different_publications_cannot_release_together(self):
        second = self.make_publication(2)
        publication_ids = [self.publication.pk, second.pk]

        def publish(index):
            try:
                return publish_ready_autopost(
                    publication_ids[index]
                ).pk
            except ValidationError:
                return None

        results = self.execute_two(publish)

        self.assertEqual(
            sum(result is not None for result in results),
            1,
        )

        self.assertEqual(
            FeedPost.objects.filter(user=self.user).count(),
            1,
        )

        self.assert_balances(15, 5)
