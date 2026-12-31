import json

from datetime import timedelta
from unittest.mock import patch

from PIL import Image

from django.core.management import call_command
from django.utils import timezone

from auctions.models import ScheduledPublication

from auctions.management.commands import (
    generate_ai_publications as generator,
)

from auctions.ai_services.legacy_publication_reservation import (
    reserve_ai_publication,
)

from auctions.tests_phase14.test_paid_recycling import (
    PaidRecyclingTests,
)


class RecyclingIntegrationTests(PaidRecyclingTests):

    def make_image(self, path):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)

        Image.new(
            "RGB",
            (320, 240),
            (80, 120, 160),
        ).save(file, format="WEBP")

    def seed_paid_post(self, path="PackA/one.webp"):
        self.make_image(path)

        item = self.make_publication(
            "seed",
            image=False,
        )

        item.source_path = path
        item.save(update_fields=["source_path"])

        self.publish(item)

        self.assertEqual(
            item.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        return item

    def generate(self, *, suffix=False, dry_run=False):
        manifest = self.root / "manifest.json"

        manifest.write_text(
            json.dumps({
                "creators": [{
                    "account": self.creator.username,
                    "packs": ["PackA"],
                    "avatar_source": None,
                    "post_style": {
                        "hashtags": [
                            self.creator.username,
                            "Creative",
                            "Daily",
                            "Travel",
                            "Photo",
                            "Nature",
                        ],
                    },
                }],
            })
        )

        with (
            patch.object(
                generator,
                "MANIFEST_PATH",
                manifest,
            ),
            patch.object(
                generator,
                "suffix_enabled",
                return_value=suffix,
            ),
            patch.object(
                generator.settings,
                "CREATOR_VISION_COPY_ENABLED",
                False,
            ),
            patch.object(
                generator,
                "prepare_claimed_ai_publication",
                return_value=False,
            ),
            patch.object(
                generator,
                "prepare_claimed_v2_ai_publication",
                return_value=False,
            ),
            patch.dict(
                "os.environ",
                {"FANZ_AUTOPOSTER_V2_ENABLED": "1"},
            ),
        ):
            call_command(
                "generate_ai_publications",
                source_root=str(self.root),
                dry_run=dry_run,
            )

    def test_automatic_recycling_and_second_charge(self):
        first = self.seed_paid_post()

        self.generate()

        second = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            second.source_path,
            first.source_path,
        )

        self.assertEqual(
            second.publication_key,
            f"ai:recycle:v1:{self.creator.pk}:{first.pk}",
        )

        self.assertGreaterEqual(
            second.scheduled_for,
            first.published_at + timedelta(hours=24),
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
            pk=second.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )

        second.refresh_from_db()

        self.publish(second)

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_balances(90, 1010)
        self.assert_payments(2)

        self.assertTrue(
            (self.root / first.source_path).exists()
        )

    def test_fresh_upload_preferred(self):
        first = self.seed_paid_post()

        self.make_image("PackA/fresh.webp")

        self.generate()

        item = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            item.source_path,
            "PackA/fresh.webp",
        )

        self.assertFalse(
            item.publication_key.startswith(
                "ai:recycle:v1:"
            )
        )

        self.assert_payments(1)

    def test_recycling_v2_preparation_reservation(self):
        first = self.seed_paid_post()

        self.generate(suffix=True)

        item = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_DRAFT,
        )

        self.assertEqual(
            item.campaign_key,
            "ai_v2_preparing",
        )

        self.assertEqual(
            item.publication_key,
            f"ai:recycle:v1:{self.creator.pk}:{first.pk}",
        )

        self.assert_payments(1)

    def test_stale_recycling_anchor_rejected(self):
        first = self.seed_paid_post()

        item = reserve_ai_publication(
            creator=self.creator,
            publication_key=(
                f"ai:recycle:v1:{self.creator.pk}:{first.pk}"
            ),
            source_path=first.source_path,
            scheduled_for=timezone.now() + timedelta(days=2),
            title="Synthetic stale reservation",
            content="Synthetic stale reservation",
            expected_paid_anchor_id=0,
        )

        self.assertIsNone(item)
        self.assert_payments(1)

    def test_dry_run_does_not_reserve_or_charge(self):
        first = self.seed_paid_post()

        self.generate(dry_run=True)

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).count(),
            1,
        )

        self.assert_payments(1)

    def test_recycled_publication_requires_billing(self):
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

        self.assertNotEqual(
            item.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertIsNone(item.feed_post_id)
        self.assert_payments(1)

        self.assertTrue(
            (self.root / first.source_path).exists()
        )
