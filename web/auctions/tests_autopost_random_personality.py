from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from auctions.ai_services.autopost_public_personality import (
    PERSONALITY_MARKERS,
    mark_public_personality,
    select_public_personality,
)
from auctions.ai_services.autopost_reservations import reserve_autopost
from auctions.ai_services.autopost_suffixes import PERSONALITIES
from auctions.forms_autopost import AutoPostConfigurationForm
from auctions.forms_autopost_public import PublicAutoPostForm
from auctions.models import (
    AutoPostConfiguration,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
)
from auctions import tests_autopost_public_payments as fixtures


class RandomPersonalityTests(SimpleTestCase):

    def select(self, sequence, account_id=97, configured="random"):
        return select_public_personality(
            account_id=account_id,
            sequence=sequence,
            configured=configured,
        )

    def test_each_cycle_contains_all_five_personalities(self):
        for account in (97, 121, 136, 137, 288):
            for first in range(1, 101, 5):
                values = [
                    self.select(number, account)
                    for number in range(first, first + 5)
                ]

                self.assertEqual(set(values), set(PERSONALITIES))
                self.assertEqual(len(set(values)), 5)

    def test_rotation_is_repeatable(self):
        first = [self.select(n) for n in range(1, 21)]
        second = [self.select(n) for n in range(1, 21)]

        self.assertEqual(first, second)

    def test_fixed_personalities_are_preserved(self):
        for personality in PERSONALITIES:
            self.assertEqual(
                self.select(1, configured=personality),
                personality,
            )

    def test_unique_multilingual_markers(self):
        self.assertEqual(len(set(PERSONALITY_MARKERS.values())), 5)

        for personality, marker in PERSONALITY_MARKERS.items():
            result = mark_public_personality(
                personality=personality,
                translations={
                    "en": "Hello",
                    "es": "Hola",
                    "pt": "Ola",
                },
            )

            self.assertEqual(set(result), {"en", "es", "pt"})

            self.assertTrue(all(
                text.startswith(marker + " ")
                for text in result.values()
            ))

    def test_random_rejected_for_legacy_configuration(self):
        config = AutoPostConfiguration(
            account_id=1,
            billing_mode="legacy",
            personality="random",
        )

        with self.assertRaises(ValidationError):
            config.clean()

    def test_public_form_exposes_random_legacy_form_does_not(self):
        public = PublicAutoPostForm()
        legacy = AutoPostConfigurationForm()

        self.assertIn(
            "random",
            dict(public.fields["personality"].choices),
        )

        self.assertNotIn(
            "random",
            dict(legacy.fields["personality"].choices),
        )

        self.assertEqual(
            public.fields["personality"].initial,
            "friendly",
        )


class RandomPersonalityReservationTests(TestCase):

    setUp = fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = fixtures.PublicAutoPostPaymentTests.make_publication

    def test_reservations_freeze_personality_and_markers(self):
        self.publication.delete()

        self.config.personality = "random"
        self.config.enabled_campaigns = ["custom"]
        self.config.custom_cta_title = "Explore FANZ"
        self.config.custom_cta_url = "https://fanz.to/"
        self.config.cta_every = 3
        self.config.save()

        selected = []

        for number in range(1, 6):
            options = {
                "account_id": self.user.pk,
                "request_key": f"random-{number}",
                "scheduled_for": timezone.now() + timedelta(hours=1),
            }

            publication = reserve_autopost(**options)

            retry = reserve_autopost(**options)

            self.assertEqual(retry.pk, publication.pk)
            self.assertEqual(retry.personality, publication.personality)
            self.assertEqual(
                retry.suffix_translations,
                publication.suffix_translations,
            )

            selected.append(publication.personality)

            marker = PERSONALITY_MARKERS[publication.personality]

            for text in publication.suffix_translations.values():
                self.assertTrue(text.startswith(marker + " "))

            if number == 3:
                self.assertEqual(publication.campaign, "custom")
                self.assertEqual(
                    publication.destination_url,
                    "https://fanz.to/",
                )

            publication.status = AutoPostPublication.STATUS_FAILED
            publication.next_retry_at = None
            publication.save(
                update_fields=["status", "next_retry_at"]
            )

        self.assertEqual(set(selected), set(PERSONALITIES))

        self.config.refresh_from_db()
        self.wallet.refresh_from_db()

        self.assertEqual(self.config.personality, "random")
        self.assertEqual(self.wallet.credits, 20)

        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.exists()
        )
