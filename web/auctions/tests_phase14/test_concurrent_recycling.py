import io
import json

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from PIL import Image

from django.core.management import call_command
from django.db import (
    connection,
    connections,
    close_old_connections,
)
from django.utils import timezone

from auctions.models import (
    FeedPost,
    ScheduledPublication,
)

from auctions.management.commands import (
    generate_ai_publications as generator,
)

from auctions.tests_phase14.test_cut17_publication_concurrency import (
    Cut17PublicationConcurrencyTests,
)


class ConcurrentRecyclingTests(Cut17PublicationConcurrencyTests):

    def write_webp(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)

        Image.new(
            "RGB",
            (320, 240),
            (80, 120, 160),
        ).save(path, format="WEBP")

    def seed_paid_image(self):
        path = "PackA/reusable.webp"

        self.write_webp(path)

        first = ScheduledPublication.objects.create(
            creator=self.creator,
            publication_key="ai:concurrent:seed",
            source_path=path,
            title="Synthetic first publication",
            content="Synthetic first paid publication",
            scheduled_for=timezone.now() - timedelta(minutes=1),
            status=ScheduledPublication.STATUS_QUEUED,
        )

        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
            publication_id=first.pk,
        )

        first.refresh_from_db()

        self.assertEqual(
            first.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assert_payments(1)
        self.assertEqual(self.balance(self.creator), 95)

        return first

    def run_generators(self, suffix=False):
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
                            "Photo",
                            "Nature",
                            "Travel",
                        ],
                    },
                }]
            })
        )

        barrier = Barrier(4)

        def synthetic_copy(**kwargs):
            # All four workers must reach proposal preparation
            # before any worker can reserve a publication.
            barrier.wait(timeout=20)

            return {
                "title": "Synthetic concurrent publication",
                "caption": "A fresh perspective.",
                "hashtags": kwargs["approved_hashtags"][:4],
            }

        def worker(seed):
            close_old_connections()

            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SET statement_timeout = '30s'")

                call_command(
                    "generate_ai_publications",
                    source_root=str(self.root),
                    seed=seed,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                )

            finally:
                connections.close_all()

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
                True,
            ),
            patch.object(
                generator,
                "generate_creator_post_copy",
                side_effect=synthetic_copy,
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
            with ThreadPoolExecutor(
                max_workers=4
            ) as executor:

                futures = [
                    executor.submit(worker, seed)
                    for seed in range(4)
                ]

                for future in futures:
                    future.result(timeout=60)

    def test_four_schedulers_four_publishers_one_charge(self):
        first = self.seed_paid_image()

        self.run_generators()

        second = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            second.publication_key,
            f"ai:recycle:v1:{self.creator.pk}:{first.pk}",
        )

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).count(),
            2,
        )

        self.assert_payments(1)

        # Move only synthetic timestamps to the next eligible day.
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

        self.run_workers([second.pk] * 4)

        second.refresh_from_db()

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            FeedPost.objects.filter(
                user=self.creator
            ).count(),
            2,
        )

        self.assertEqual(self.balance(self.creator), 90)
        self.assertEqual(self.balance(self.platform), 1010)
        self.assert_payments(2)

        self.assertTrue(
            (self.root / first.source_path).exists()
        )

    def test_four_fresh_schedulers_one_reservation(self):
        first = self.seed_paid_image()

        for index in range(4):
            self.write_webp(
                f"PackA/new-{index}.webp"
            )

        self.run_generators()

        item = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertTrue(
            item.source_path.startswith("PackA/new-")
        )

        self.assertNotEqual(
            item.source_path,
            first.source_path,
        )

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).count(),
            2,
        )

        self.assert_payments(1)

    def test_four_v2_recycling_schedulers_one_draft(self):
        first = self.seed_paid_image()

        self.run_generators(suffix=True)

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

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.creator
            ).count(),
            2,
        )

        self.assert_payments(1)
