from collections import Counter
from unittest import TestCase

from auctions.ai_services.autopost_media_rotation import (
    choose_public_media_id,
)


class PublicMediaRotationTests(TestCase):

    def choose(self, ids, counts, previous=None, key="publication-1"):
        return choose_public_media_id(
            eligible_ids=ids,
            publication_counts=counts,
            previous_id=previous,
            publication_key=key,
        )

    def test_unused_media_priority(self):
        selected = self.choose([1, 2, 3], {1: 4, 2: 1})
        self.assertEqual(selected, 3)

    def test_complete_collection_then_recycle(self):
        ids = list(range(1, 11))
        counts = Counter()
        previous = None

        for cycle in range(5):
            selected_cycle = []

            for slot in range(10):
                selected = self.choose(
                    ids,
                    counts,
                    previous,
                    key=f"cycle-{cycle}-slot-{slot}",
                )

                self.assertNotEqual(selected, previous)

                selected_cycle.append(selected)
                counts[selected] += 1
                previous = selected

            self.assertEqual(set(selected_cycle), set(ids))

        self.assertEqual(sum(counts.values()), 50)

    def test_new_upload_receives_priority(self):
        selected = self.choose(
            [1, 2, 3, 4],
            {1: 5, 2: 5, 3: 5},
            previous=1,
        )

        self.assertEqual(selected, 4)

    def test_single_image_can_publish_repeatedly(self):
        self.assertEqual(
            self.choose([9], {9: 100}, previous=9),
            9,
        )

    def test_missing_or_inactive_media_not_selected(self):
        self.assertEqual(
            self.choose([2], {1: 0, 2: 10}),
            2,
        )

    def test_retry_selection_is_deterministic(self):
        first = self.choose([1, 2, 3, 4], {})
        second = self.choose([4, 3, 2, 1], {})

        self.assertEqual(first, second)

    def test_no_available_media(self):
        with self.assertRaises(ValueError):
            self.choose([], {})

    def test_previous_image_avoided_if_alternative_exists(self):
        selected = self.choose(
            [1, 2],
            {1: 1, 2: 10},
            previous=1,
        )

        self.assertEqual(selected, 2)
