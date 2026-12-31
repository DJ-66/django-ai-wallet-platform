import json

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone

from auctions.models import ScheduledPublication

from auctions.management.commands import (
    generate_ai_publications as generator,
)

from auctions.tests_phase14.test_recycling_integration import (
    RecyclingIntegrationTests,
)

from auctions.tests_phase14.test_concurrent_recycling import (
    ConcurrentRecyclingTests,
)


class FirstPublicationRecoveryTests(RecyclingIntegrationTests):

    def failed_first(self, minutes_ago=61):
        path = "PackA/first.webp"

        self.make_image(path)

        item = self.make_publication(
            "first-failed",
            image=False,
        )

        ScheduledPublication.objects.filter(
            pk=item.pk
        ).update(
            source_path=path,
            status=ScheduledPublication.STATUS_FAILED,
            last_error="Synthetic first publication failure",
            updated_at=timezone.now() - timedelta(
                minutes=minutes_ago
            ),
        )

        item.refresh_from_db()

        return item

    def test_failed_first_publication_retried_and_charged(self):
        failed = self.failed_first()

        self.generate()

        retry = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            retry.source_path,
            failed.source_path,
        )

        self.assertEqual(
            retry.publication_key,
            f"ai:retry:v1:{self.creator.pk}:{failed.pk}:{failed.pk}",
        )

        self.assert_payments(0)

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

        self.assert_balances(95, 1005)
        self.assert_payments(1)

        self.assertTrue(
            (self.root / retry.source_path).exists()
        )

        failed.refresh_from_db()

        self.assertEqual(
            failed.status,
            ScheduledPublication.STATUS_FAILED,
        )

    def test_recent_first_failure_respects_cooldown(self):
        self.failed_first(minutes_ago=1)

        self.generate()

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )

        self.assert_payments(0)

    def test_failed_first_with_receipt_not_retried(self):
        first = self.seed_paid_post()

        # Deliberately inconsistent synthetic state.
        # The payment receipt must prevent a replacement.
        ScheduledPublication.objects.filter(
            pk=first.pk
        ).update(
            status=ScheduledPublication.STATUS_FAILED,
            published_at=None,
            feed_post=None,
            updated_at=timezone.now() - timedelta(minutes=61),
        )

        self.generate()

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )

        self.assert_payments(1)

    def test_first_retry_requires_billing_authorization(self):
        self.failed_first()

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

        self.assert_payments(0)

        self.assertTrue(
            (self.root / item.source_path).exists()
        )

    def test_missing_pack_does_not_abort_other_creators(self):
        other = get_user_model().objects.create_user(
            username="IndependentCreator"
        )

        self.make_image("PackB/available.webp")

        manifest = self.root / "missing-pack-manifest.json"

        def identity(user, pack):
            return {
                "account": user.username,
                "packs": [pack],
                "avatar_source": None,
                "post_style": {
                    "hashtags": [
                        user.username,
                        "Creative",
                        "Daily",
                        "Photo",
                        "Nature",
                        "Travel",
                    ],
                },
            }

        manifest.write_text(
            json.dumps({
                "creators": [
                    identity(self.creator, "MissingPack"),
                    identity(other, "PackB"),
                ]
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
                return_value=False,
            ),
            patch.object(
                generator.settings,
                "CREATOR_VISION_COPY_ENABLED",
                False,
            ),
        ):
            call_command(
                "generate_ai_publications",
                source_root=str(self.root),
            )

        self.assertFalse(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).exists()
        )

        self.assertTrue(
            ScheduledPublication.objects.filter(
                creator=other,
                status=ScheduledPublication.STATUS_QUEUED,
            ).exists()
        )


class ConcurrentRetryTests(ConcurrentRecyclingTests):

    def test_four_workers_recover_one_failed_recycling_cycle(self):
        first = self.seed_paid_image()

        self.run_generators()

        failed = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        ScheduledPublication.objects.filter(
            pk=failed.pk
        ).update(
            status=ScheduledPublication.STATUS_FAILED,
            updated_at=timezone.now() - timedelta(minutes=61),
        )

        self.run_generators()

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
            pk=first.pk
        ).update(
            published_at=timezone.now() - timedelta(hours=25)
        )

        ScheduledPublication.objects.filter(
            pk=retry.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )

        self.run_workers([retry.pk] * 4)

        retry.refresh_from_db()

        self.assertEqual(
            retry.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(self.balance(self.creator), 90)
        self.assert_payments(2)

    def test_four_workers_recover_one_failed_first_publication(self):
        path = "PackA/first.webp"

        self.write_webp(path)

        failed = ScheduledPublication.objects.create(
            creator=self.creator,
            publication_key="ai:concurrent:first-failure",
            source_path=path,
            title="Synthetic initial failure",
            content="Synthetic initial failure",
            scheduled_for=timezone.now() - timedelta(hours=2),
            status=ScheduledPublication.STATUS_FAILED,
        )

        ScheduledPublication.objects.filter(
            pk=failed.pk
        ).update(
            updated_at=timezone.now() - timedelta(minutes=61)
        )

        self.run_generators()

        retry = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            retry.publication_key,
            f"ai:retry:v1:{self.creator.pk}:{failed.pk}:{failed.pk}",
        )

        ScheduledPublication.objects.filter(
            pk=retry.pk
        ).update(
            scheduled_for=timezone.now() - timedelta(minutes=1)
        )

        self.run_workers([retry.pk] * 4)

        retry.refresh_from_db()

        self.assertEqual(
            retry.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(self.balance(self.creator), 95)
        self.assert_payments(1)
