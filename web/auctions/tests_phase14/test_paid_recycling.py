from datetime import timedelta
from unittest.mock import patch

from django.db import transaction
from django.utils import timezone

from PIL import Image

from auctions.models import (
    ScheduledPublication,
    AutoPostPublicationBillingReceipt,
    BidWallet,
)

from auctions.ai_services.autopost_publication_billing import (
    record_publication_fee,
)

from auctions.tests_phase14.test_cut17_publication_billing import (
    Cut17PublicationBillingTests,
)


class PaidRecyclingTests(Cut17PublicationBillingTests):

    def first_webp(self):
        publication = self.make_publication(
            "shared",
            image=False,
        )

        publication.source_path = "recyclable.webp"

        publication.save(
            update_fields=["source_path"]
        )

        path = self.root / publication.source_path

        Image.new(
            "RGB",
            (320, 240),
            (80, 120, 160),
        ).save(path, format="WEBP")

        original = path.read_bytes()

        self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            path.read_bytes(),
            original,
        )

        self.assert_balances(95, 1005)
        self.assert_payments(1)

        return publication, original

    def next_webp(self, previous):
        # Advance only the synthetic database publication timestamp.
        ScheduledPublication.objects.filter(
            pk=previous.pk
        ).update(
            published_at=timezone.now() - timedelta(hours=25)
        )

        publication = self.make_publication(
            "repeated",
            image=False,
        )

        publication.source_path = previous.source_path

        publication.publication_key = (
            f"ai:recycle:v1:{self.creator.pk}:{previous.pk}"
        )

        publication.save(
            update_fields=[
                "source_path",
                "publication_key",
            ]
        )

        return publication

    def test_same_webp_two_independent_paid_publications(self):
        first, original = self.first_webp()

        second = self.next_webp(first)

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertNotEqual(
            first.feed_post_id,
            second.feed_post_id,
        )

        self.assertNotEqual(
            first.publication_key,
            second.publication_key,
        )

        self.assertEqual(
            first.source_path,
            second.source_path,
        )

        self.assertEqual(
            (self.root / second.source_path).read_bytes(),
            original,
        )

        self.assert_balances(90, 1010)
        self.assert_payments(2)

        first_receipt = (
            AutoPostPublicationBillingReceipt.objects.get(
                publication=first
            )
        )

        second_receipt = (
            AutoPostPublicationBillingReceipt.objects.get(
                publication=second
            )
        )

        self.assertNotEqual(
            first_receipt.payment_transaction_id,
            second_receipt.payment_transaction_id,
        )

        self.assertEqual(
            first_receipt.payment_transaction.amount,
            5,
        )

        self.assertEqual(
            second_receipt.payment_transaction.amount,
            5,
        )

        with transaction.atomic():
            record_publication_fee(second)
            record_publication_fee(second)

        self.assert_balances(90, 1010)
        self.assert_payments(2)

    def test_recycled_media_underfunded_then_resumed(self):
        first, original = self.first_webp()

        second = self.next_webp(first)

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=4)

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertIsNone(second.feed_post_id)
        self.assert_payments(1)

        self.assertEqual(
            (self.root / second.source_path).read_bytes(),
            original,
        )

        BidWallet.objects.filter(
            pk=self.customer_wallet.pk
        ).update(credits=20)

        ScheduledPublication.objects.filter(
            pk=second.pk
        ).update(
            billing_retry_at=timezone.now() - timedelta(seconds=1)
        )

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(15, 1010)
        self.assert_payments(2)

        self.assertEqual(
            (self.root / second.source_path).read_bytes(),
            original,
        )

    def test_nonbillable_source_consumption_preserved(self):
        publication = self.make_publication("nonbillable")

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED":
                    "false",
            },
        ):
            self.publish(publication)

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertFalse(
            (self.root / publication.source_path).exists()
        )

        self.assert_balances(100, 1000)
        self.assert_payments(0)
