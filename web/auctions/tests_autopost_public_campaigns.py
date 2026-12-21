from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone, translation

from auctions.ai_services.autopost_public_campaigns import (
    compose_public_autopost_suffix,
)
from auctions.ai_services.autopost_composer import (
    compose_autopost_suffix,
)
from auctions.ai_services.autopost_public_personality import (
    PERSONALITY_MARKERS,
)
from auctions.ai_services.autopost_reservations import reserve_autopost
from auctions.forms_autopost_public import PublicAutoPostForm

from auctions.models import (
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
)

from auctions import tests_autopost_public_payments as fixtures


PLATFORM = ("founder", "credits", "autopost")
ALL = PLATFORM + ("custom",)


class PublicCampaignRotationTests(SimpleTestCase):

    def compose(self, number, campaigns, frequency=3):
        return compose_public_autopost_suffix(
            publication_key=f"public-campaign-{number}",
            post_number=number,
            cta_every=frequency,
            personality="friendly",
            enabled_campaigns=campaigns,
            custom_title="Visit our business",
        )

    def sequence(self, count, campaigns, frequency=3):
        return [
            self.compose(n, campaigns, frequency).campaign
            for n in range(1, count + 1)
        ]

    def test_platform_campaigns_rotate_every_post(self):
        expected = list(PLATFORM) * 3

        for frequency in (1, 3, 10):
            self.assertEqual(
                self.sequence(9, PLATFORM, frequency),
                expected,
            )

    def test_custom_campaign_reserves_every_third_post(self):
        self.assertEqual(
            self.sequence(9, ALL),
            [
                "founder", "credits", "custom",
                "autopost", "founder", "custom",
                "credits", "autopost", "custom",
            ],
        )

    def test_only_custom_selected(self):
        self.assertEqual(
            self.sequence(6, ("custom",)),
            [None, None, "custom", None, None, "custom"],
        )

    def test_custom_every_post(self):
        self.assertEqual(
            self.sequence(5, ALL, 1),
            ["custom"] * 5,
        )

    def test_selected_platform_subset(self):
        self.assertEqual(
            self.sequence(6, ("autopost", "founder")),
            ["founder", "autopost"] * 3,
        )

    def test_no_campaigns_remains_organic(self):
        self.assertEqual(
            self.sequence(6, ()),
            [None] * 6,
        )

    def test_multilingual_suffixes_preserved(self):
        for number in range(1, 10):
            suffix = self.compose(number, ALL)

            self.assertEqual(suffix.kind, "cta")
            self.assertEqual(
                set(suffix.translations),
                {"en", "es", "pt"},
            )

            self.assertTrue(all(
                suffix.translations.values()
            ))

    def test_legacy_campaign_schedule_unchanged(self):
        observed = [
            compose_autopost_suffix(
                publication_key=f"legacy-{n}",
                post_number=n,
                cta_every=3,
                personality="friendly",
                enabled_campaigns=PLATFORM,
            ).campaign
            for n in range(1, 10)
        ]

        self.assertEqual(
            observed,
            [
                None, None, "founder",
                None, None, "credits",
                None, None, "autopost",
            ],
        )

    def test_localized_dashboard_label(self):
        labels = {
            "en": "Custom promotion frequency",
            "es": "Frecuencia de promoción personalizada",
            "pt": "Frequência da promoção personalizada",
        }

        for language, expected in labels.items():
            with translation.override(language):
                field = PublicAutoPostForm().fields["cta_every"]

                self.assertEqual(str(field.label), expected)

                if language != "en":
                    self.assertNotIn(
                        "Use your custom link",
                        str(field.help_text),
                    )


class PublicCampaignReservationTests(TestCase):

    setUp = fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = fixtures.PublicAutoPostPaymentTests.make_publication

    def test_reservations_freeze_new_campaign_rotation(self):
        self.publication.delete()

        self.config.enabled_campaigns = list(ALL)
        self.config.custom_cta_title = "Visit our business"
        self.config.custom_cta_url = "https://example.com/"
        self.config.cta_every = 3
        self.config.personality = "random"
        self.config.next_sequence = 1
        self.config.save()

        expected = [
            "founder", "credits", "custom",
            "autopost", "founder", "custom",
        ]

        for number, campaign in enumerate(expected, 1):
            options = {
                "account_id": self.user.pk,
                "request_key": f"campaign-test-{number}",
                "scheduled_for": timezone.now() + timedelta(hours=1),
            }

            publication = reserve_autopost(**options)

            self.assertEqual(
                publication.sequence_number, number
            )
            self.assertEqual(publication.campaign, campaign)
            self.assertTrue(publication.destination_url)

            marker = PERSONALITY_MARKERS[publication.personality]

            self.assertTrue(all(
                text.startswith(marker + " ")
                for text in publication.suffix_translations.values()
            ))

            retry = reserve_autopost(**options)

            self.assertEqual(retry.pk, publication.pk)
            self.assertEqual(
                retry.suffix_translations,
                publication.suffix_translations,
            )

            publication.status = AutoPostPublication.STATUS_FAILED
            publication.next_retry_at = None

            publication.save(update_fields=[
                "status", "next_retry_at",
            ])

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 20)

        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.exists()
        )
