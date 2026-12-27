from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from auctions.discovery_services import get_live_hashtag_auctions
from auctions.hashtag_intelligence import (
    CTA,
    LISTINGS,
    TOPICS,
    auction_overlay,
    eligible_feed,
    fnr_cta,
    title_fingerprint,
    with_creator_hashtag,
)
from auctions.models import Auction, DigitalItem, Hashtag


class HashtagIntelligenceV1Tests(SimpleTestCase):

    def creator(self, name="Mia", platform=True):
        return SimpleNamespace(
            username=name,
            is_active=True,
            profile=SimpleNamespace(
                is_platform_account=platform,
                is_ai_creator=True,
                is_ai_influencer=False,
            ),
        )

    def test_hashtag_v1_complete_mapping(self):
        self.assertEqual(len(LISTINGS), 53)
        for _, _, group in LISTINGS.values():
            self.assertEqual(len(set(TOPICS[group].split())), 5)

    def test_hashtag_v1_numeric_exclusions(self):
        self.assertFalse(eligible_feed("723"))
        self.assertFalse(eligible_feed("auctions"))
        self.assertTrue(eligible_feed("creatorlife"))

    def test_hashtag_v1_localized_ctas(self):
        for language in ("en", "es", "pt"):
            self.assertEqual(len(CTA[language]), 8)
            message = fnr_cta("fashion", 2, language)
            self.assertIn(message, CTA[language])
            self.assertEqual(
                message, fnr_cta("fashion", 2, language)
            )

    @override_settings(HASHTAG_INTELLIGENCE_V1_ENABLED=True)
    def test_hashtag_v1_creator_slot(self):
        original = [
            "fashion", "beauty", "style",
            "portrait", "lifestyle", "FANZ",
        ]
        result = with_creator_hashtag(original, self.creator())

        self.assertEqual(len(result), 6)
        self.assertEqual(result[-1], "FANZ")
        self.assertEqual(result[-2], "mia")
        self.assertEqual(original[-2], "lifestyle")

    @override_settings(HASHTAG_INTELLIGENCE_V1_ENABLED=True)
    def test_hashtag_v1_legacy_five_plus_fanz(self):
        result = with_creator_hashtag(
            ["fashion", "beauty", "style", "selfie", "lifestyle"],
            self.creator(),
        ) + ["FANZ"]

        self.assertEqual(len(result), 6)
        self.assertEqual(result[-2:], ["mia", "FANZ"])

    @override_settings(HASHTAG_INTELLIGENCE_V1_ENABLED=True)
    def test_hashtag_v1_creator_deduplication(self):
        tags = [
            "MIA", "beauty", "style",
            "portrait", "lifestyle", "FANZ",
        ]
        self.assertEqual(
            with_creator_hashtag(tags, self.creator()), tags
        )

    @override_settings(HASHTAG_INTELLIGENCE_V1_ENABLED=True)
    def test_hashtag_v1_customer_untouched(self):
        tags = ["fashion", "beauty", "style", "selfie", "FANZ"]
        self.assertEqual(
            with_creator_hashtag(
                tags, self.creator(platform=False)
            ),
            tags,
        )

    @override_settings(HASHTAG_INTELLIGENCE_V1_ENABLED=False)
    def test_hashtag_v1_flag_off(self):
        tags = ["fashion", "beauty", "style", "selfie", "FANZ"]
        self.assertEqual(
            with_creator_hashtag(tags, self.creator()), tags
        )


class HashtagIntelligenceV1AuctionTests(TestCase):

    def test_hashtag_v1_order_identity_and_live_eligibility(self):
        now = timezone.now()
        item = DigitalItem.objects.create(title="Synthetic fixture")
        tag = Hashtag.objects.create(name="fashion")

        def listing(title, hours):
            return Auction.objects.create(
                title=title,
                digital_item=item,
                status="live",
                starts_at=now - timedelta(days=1),
                ends_at=now + timedelta(hours=hours),
            )

        later = listing("Later auction", 4)
        earlier = listing("Earlier auction", 2)
        expired = listing("Expired auction", -1)
        wrong = listing("Changed title", 1)

        later.hashtags.add(tag)
        earlier.hashtags.add(tag)

        mapping = {
            later.pk: (
                title_fingerprint(later.title), "", "curvy"
            ),
            earlier.pk: (
                title_fingerprint(earlier.title), "", "curvy"
            ),
            expired.pk: (
                title_fingerprint(expired.title), "", "curvy"
            ),
            wrong.pk: (
                title_fingerprint("Original title"), "", "curvy"
            ),
        }

        with patch.dict(
            LISTINGS, mapping, clear=True
        ):
            result = list(
                get_live_hashtag_auctions(
                    tag, extra_matches=auction_overlay("fashion")
                ).values_list("pk", flat=True)
            )

        self.assertEqual(result, [earlier.pk, later.pk])
