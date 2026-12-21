from django.test import SimpleTestCase

from auctions.models import AutoPostConfiguration
from auctions.ai_services.autopost_composer import (
    compose_autopost_suffix,
)


class FriendlyPersonalityTests(SimpleTestCase):

    def compose(self, number=1, **overrides):
        options = {
            "publication_key": f"friendly:test:{number}",
            "post_number": number,
            "cta_every": 3,
            "personality": "friendly",
            "enabled_campaigns": (),
        }
        options.update(overrides)
        return compose_autopost_suffix(**options)

    def test_multilingual_organic_copy(self):
        for number in range(1, 20):
            result = self.compose(number)
            self.assertEqual(result.kind, "personality")
            self.assertEqual(
                set(result.translations),
                {"en", "es", "pt"},
            )
            self.assertTrue(all(result.translations.values()))

    def test_all_builtin_campaigns(self):
        for campaign in ("founder", "credits", "autopost"):
            with self.subTest(campaign=campaign):
                result = self.compose(
                    3, enabled_campaigns=(campaign,)
                )
                self.assertEqual(result.kind, "cta")
                self.assertEqual(result.campaign, campaign)
                self.assertEqual(
                    set(result.translations),
                    {"en", "es", "pt"},
                )

    def test_deterministic_retry(self):
        self.assertEqual(self.compose(7), self.compose(7))

    def test_legacy_personality_defaults_preserved(self):
        self.assertEqual(
            AutoPostConfiguration().personality,
            "snarky",
        )
        self.assertEqual(
            set(dict(AutoPostConfiguration.PERSONALITY_CHOICES)),
            {
                "flirty", "snarky", "savage",
                "dominatrix", "friendly", "random",
            },
        )
