import json
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from auctions.models import ScheduledPublication

from auctions.ai_services.legacy_publication_reservation import (
    paid_fresh_publication_key,
    reserve_ai_publication,
)

from auctions.tests_phase14.test_recycling_integration import (
    RecyclingIntegrationTests,
)


class PaidAuthorizationTests(RecyclingIntegrationTests):

    def fresh(self, *, suffix=False):
        self.make_image("PackA/fresh.webp")
        self.generate(suffix=suffix)

        item = ScheduledPublication.objects.get(
            creator=self.creator,
        )

        self.assertEqual(
            item.publication_key,
            paid_fresh_publication_key(
                creator_id=self.creator.pk,
                source_path=item.source_path,
            ),
        )

        self.assert_payments(0)
        return item

    def make_due(self, item):
        ScheduledPublication.objects.filter(
            pk=item.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )
        item.refresh_from_db()

    def assert_unpublished_and_uncharged(self, item):
        item.refresh_from_db()

        self.assertNotEqual(
            item.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertIsNone(item.feed_post_id)
        self.assertIsNone(item.published_at)
        self.assertTrue(
            (self.root / item.source_path).exists()
        )
        self.assert_balances(100, 1000)
        self.assert_payments(0)

    def test_fresh_paid_publication_charges_and_retains(self):
        item = self.fresh()
        self.make_due(item)

        original = (self.root / item.source_path).read_bytes()

        self.publish(item)

        self.assertEqual(
            item.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )
        self.assert_balances(95, 1005)
        self.assert_payments(1)

        self.assertEqual(
            (self.root / item.source_path).read_bytes(),
            original,
        )

    def test_billing_disabled_then_restored(self):
        item = self.fresh()
        self.make_due(item)

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "false",
            },
        ):
            with self.assertRaises(RuntimeError):
                self.publish(item)

        self.assert_unpublished_and_uncharged(item)

        self.assertEqual(
            item.status,
            ScheduledPublication.STATUS_FAILED,
        )

        ScheduledPublication.objects.filter(
            pk=item.pk
        ).update(
            updated_at=timezone.now() - timedelta(minutes=61)
        )

        self.generate()

        retry = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            retry.publication_key,
            f"ai:retry:v1:{self.creator.pk}:{item.pk}:{item.pk}",
        )

        self.make_due(retry)
        self.publish(retry)

        self.assertEqual(
            retry.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )
        self.assert_balances(95, 1005)
        self.assert_payments(1)

    def test_removed_pilot_authorization_denies_publication(self):
        item = self.fresh()
        self.make_due(item)

        replacement_ids = [
            value
            for value in range(2000000, 2000050)
            if value != self.creator.pk
        ][:46]

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS":
                    json.dumps(replacement_ids),
            },
        ):
            with self.assertRaises(RuntimeError):
                self.publish(item)

        self.assert_unpublished_and_uncharged(item)

    def test_missing_billing_receipt_rolls_back_publication(self):
        item = self.fresh()
        self.make_due(item)

        with patch(
            "auctions.management.commands."
            "process_scheduled_publications.record_publication_fee",
            return_value=None,
        ):
            with self.assertRaises(RuntimeError):
                self.publish(item)

        self.assert_unpublished_and_uncharged(item)

    def test_v2_fresh_paid_reservation_has_explicit_identity(self):
        item = self.fresh(suffix=True)

        self.assertEqual(
            item.status,
            ScheduledPublication.STATUS_DRAFT,
        )
        self.assertEqual(
            item.campaign_key,
            "ai_v2_preparing",
        )
        self.assert_payments(0)

    def test_forged_fresh_paid_identity_denied(self):
        self.make_image("PackA/fresh.webp")

        item = reserve_ai_publication(
            creator=self.creator,
            publication_key=f"ai:paid:v1:{self.creator.pk}:forged",
            source_path="PackA/fresh.webp",
            scheduled_for=timezone.now() + timedelta(hours=1),
            title="Synthetic publication",
            content="Synthetic publication",
            expected_paid_anchor_id=0,
        )

        self.assertIsNone(item)
        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).exists()
        )
        self.assert_payments(0)

    def test_paid_reservation_without_anchor_denied(self):
        self.make_image("PackA/fresh.webp")

        item = reserve_ai_publication(
            creator=self.creator,
            publication_key=paid_fresh_publication_key(
                creator_id=self.creator.pk,
                source_path="PackA/fresh.webp",
            ),
            source_path="PackA/fresh.webp",
            scheduled_for=timezone.now() + timedelta(hours=1),
            title="Synthetic publication",
            content="Synthetic publication",
        )

        self.assertIsNone(item)
        self.assert_payments(0)
