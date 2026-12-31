import io
import os
import tempfile

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from auctions.management.commands import (
    generate_ai_publications as generator,
)

from auctions.models import ScheduledPublication


@override_settings(
    CREATOR_VISION_COPY_ENABLED=False,
    HASHTAG_INTELLIGENCE_V1_ENABLED=False,
)
class EmptyMediaResilienceTests(TestCase):

    def setUp(self):

        self.temp = tempfile.TemporaryDirectory()

        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)

        self.users = {}
        self.creators = []

        for account in (
            "beforecreator",
            "emptycreator",
            "aftercreator",
        ):

            user = get_user_model().objects.create_user(
                username=account,
            )

            self.users[account] = user

            pack = self.root / account

            pack.mkdir()

            if account != "emptycreator":

                for name in (
                    "first.png",
                    "second.png",
                ):

                    Image.new(
                        "RGB",
                        (8, 8),
                        color="blue",
                    ).save(pack / name)

            self.creators.append({
                "account": account,
                "packs": [account],
                "bio": "Synthetic creator",
                "post_style": {
                    "hashtags": [
                        "Lifestyle",
                        "Photography",
                        "Fashion",
                        "Creative",
                        "Travel",
                    ],
                },
            })

    def execute(
        self,
        *,
        dry_run=False,
        v2=False,
        creators=None,
    ):

        if creators is None:
            creators = self.creators

        stdout = io.StringIO()
        stderr = io.StringIO()

        with patch.object(
            generator.Command,
            "_load_manifest",
            return_value={"creators": creators},
        ), patch.object(
            generator,
            "suffix_enabled",
            return_value=v2,
        ), patch(
            "auctions.ai_services.autopost_publication_billing.billing_enabled",
            return_value=False,
        ), patch.object(
            generator,
            "generate_creator_post_copy",
            side_effect=AssertionError(
                "AI generation prohibited"
            ),
        ) as vision, patch.object(
            generator,
            "prepare_claimed_v2_ai_publication",
            return_value=False,
        ) as prepare, patch.dict(
            os.environ,
            {"FANZ_AUTOPOSTER_V2_ENABLED": "1" if v2 else "0"},
        ):

            call_command(
                "generate_ai_publications",
                source_root=str(self.root),
                seed=14,
                start_delay_minutes=60,
                dry_run=dry_run,
                stdout=stdout,
                stderr=stderr,
            )

            vision.assert_not_called()

            return stdout.getvalue(), stderr.getvalue(), prepare

    def test_empty_creator_does_not_abort_other_creators(self):

        _, stderr, _ = self.execute()

        self.assertEqual(
            set(
                ScheduledPublication.objects.values_list(
                    "creator__username",
                    flat=True,
                )
            ),
            {"beforecreator", "aftercreator"},
        )

        self.assertEqual(
            ScheduledPublication.objects.filter(
                status="queued"
            ).count(),
            2,
        )

        self.assertIn(
            "@emptycreator has no eligible decodable images; skipping creator.",
            stderr,
        )

    def test_dry_run_does_not_write_publications(self):

        stdout, _, _ = self.execute(dry_run=True)

        self.assertIn(
            "ai_publication_would_create=2",
            stdout,
        )

        self.assertFalse(
            ScheduledPublication.objects.exists()
        )

    def test_all_empty_is_nonfatal(self):

        self.execute(
            creators=[self.creators[1]],
        )

        self.assertFalse(
            ScheduledPublication.objects.exists()
        )

    def test_pending_creator_is_not_duplicated(self):

        ScheduledPublication.objects.create(
            creator=self.users["beforecreator"],
            publication_key="ai:beforecreator:existing",
            scheduled_for=timezone.now() + timedelta(hours=1),
            status="queued",
            source_path="beforecreator/first.png",
            title="Synthetic existing",
            content="Synthetic pending publication",
        )

        self.execute()

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.users["beforecreator"]
            ).count(),
            1,
        )

        self.assertEqual(
            ScheduledPublication.objects.filter(
                creator=self.users["aftercreator"]
            ).count(),
            1,
        )

    def test_existing_media_and_cadence_are_preserved(self):

        previous = timezone.now() - timedelta(hours=2)

        ScheduledPublication.objects.create(
            creator=self.users["beforecreator"],
            publication_key="ai:beforecreator:history",
            scheduled_for=previous,
            status="draft",
            campaign_key="",
            source_path="beforecreator/first.png",
            title="Synthetic history",
            content="Synthetic historical reservation",
        )

        self.execute()

        new = ScheduledPublication.objects.get(
            creator=self.users["beforecreator"],
            status="queued",
        )

        self.assertEqual(
            new.source_path,
            "beforecreator/second.png",
        )

        self.assertEqual(
            new.scheduled_for,
            previous + timedelta(hours=24),
        )

    def test_v2_reservation_and_claim_continue_for_other_creators(self):

        _, stderr, prepare = self.execute(v2=True)

        self.assertEqual(
            set(
                ScheduledPublication.objects.values_list(
                    "creator__username",
                    flat=True,
                )
            ),
            {"beforecreator", "aftercreator"},
        )

        self.assertEqual(
            ScheduledPublication.objects.filter(
                campaign_key="ai_v2_preparing",
                status="draft",
            ).count(),
            2,
        )

        self.assertEqual(prepare.call_count, 2)

        self.assertIn(
            "skipping creator",
            stderr,
        )
