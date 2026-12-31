import builtins

from unittest.mock import patch

from auctions.models import ScheduledPublication

from auctions.management.commands import (
    generate_ai_publications as generator,
)

from auctions.ai_services.autopost_media_rotation import (
    choose_public_media_id as canonical_rotation,
)

from auctions.tests_phase14.test_recycling_integration import (
    RecyclingIntegrationTests,
)


class RotationCompatibilityTests(RecyclingIntegrationTests):

    def test_rotation_exact_behavior_equivalence(self):
        cases = [
            {
                "eligible_ids": ["one.webp"],
                "publication_counts": {"one.webp": 365},
                "previous_id": "one.webp",
            },
            {
                "eligible_ids": ["one.webp", "two.webp"],
                "publication_counts": {"one.webp": 3, "two.webp": 3},
                "previous_id": "one.webp",
            },
            {
                "eligible_ids": ["one.webp", "two.webp", "three.webp"],
                "publication_counts": {"one.webp": 10, "two.webp": 1},
                "previous_id": "one.webp",
            },
        ]

        for index in range(100):
            for case in cases:
                kwargs = {
                    **case,
                    "publication_key": f"synthetic-cycle-{index}",
                }

                self.assertEqual(
                    generator.choose_public_media_id(**kwargs),
                    canonical_rotation(**kwargs),
                )

    def test_recycling_without_modern_module_available(self):
        first = self.seed_paid_post()

        original_import = builtins.__import__
        blocked = []

        def restricted_import(name, *args, **kwargs):
            if name == "auctions.ai_services.autopost_media_rotation":
                blocked.append(name)
                raise ModuleNotFoundError(name)

            return original_import(name, *args, **kwargs)

        with patch(
            "builtins.__import__",
            side_effect=restricted_import,
        ):
            self.generate()

        recycled = ScheduledPublication.objects.get(
            creator=self.creator,
            status=ScheduledPublication.STATUS_QUEUED,
        )

        self.assertEqual(
            recycled.source_path,
            first.source_path,
        )

        self.assertEqual(
            recycled.publication_key,
            f"ai:recycle:v1:{self.creator.pk}:{first.pk}",
        )

        self.assertEqual(blocked, [])
        self.assert_payments(1)
