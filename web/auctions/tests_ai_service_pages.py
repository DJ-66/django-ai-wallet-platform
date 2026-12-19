from django.template import Context, Template
from django.test import SimpleTestCase
from django.urls import reverse

from auctions.templatetags.fanz_service_pages import fanz_service_page


class AIServiceMarketingTests(SimpleTestCase):
    accounts = ("Localization", "AutoPost", "allTags", "Business", "Addons", "Premium", "DieHard")

    def test_official_services_have_three_languages(self):
        for account in self.accounts:
            for language in ("en", "es", "pt"):
                with self.subTest(account=account, language=language):
                    service = fanz_service_page(account, language, True)
                    self.assertTrue(service["title"])
                    self.assertTrue(service["headline"])
                    self.assertTrue(service["icon"])
                    self.assertGreaterEqual(len(service["benefits"]), 3)
                    self.assertTrue(service["access"])

    def test_regular_profiles_and_ai_parent_are_unchanged(self):
        for account in self.accounts:
            self.assertIsNone(fanz_service_page(account, "en", False))
        self.assertIsNone(fanz_service_page("ai", "en", True))
        self.assertIsNone(fanz_service_page("another-account", "en", True))

    def test_case_and_language_fallback(self):
        self.assertEqual(fanz_service_page("AUTOpOst", "fr", True),
                         fanz_service_page("AutoPost", "en", True))

    def render_marketing(self, account, language="en"):
        return Template(
            '{% include "auctions/includes/_ai_service_marketing.html" %}'
        ).render(Context({
            "ai_service": fanz_service_page(account, language, True),
            "language": language,
        }))

    def test_autopost_has_no_activation_or_purchase_action(self):
        html = self.render_marketing("AutoPost")
        self.assertIn("5 CR per post", html)
        self.assertIn("3 CR per post — Founder accounts", html)
        self.assertNotIn("150 Credits / 30 days", html)
        self.assertIn("Activation Coming Soon", html)
        self.assertNotIn('class="fanz-service-button"', html)
        self.assertNotIn("autopost/configure", html)

    def test_localization_is_free_and_links_to_signup(self):
        html = self.render_marketing("Localization")
        self.assertIn("100% GRATIS", html)
        self.assertIn(reverse("account_signup"), html)
        self.assertIn("Automatic direct-message localization", html)

    def test_business_links_to_addons_and_all_services(self):
        html = self.render_marketing("Business")
        self.assertIn(reverse("public_profile_root", kwargs={"username": "Addons"}), html)
        self.assertIn(reverse("public_profile_root", kwargs={"username": "ai"}), html)

    def test_spanish_and_portuguese_render(self):
        self.assertIn("Cómo empezar", self.render_marketing("Localization", "es"))
        self.assertIn("Como começar", self.render_marketing("Localization", "pt"))

    def test_autoposter_workflow_and_prices_localized(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                html = self.render_marketing("AutoPost", language)
                for marker in ("5 CR", "3 CR", "Founder", "CTA", "hashtags"):
                    self.assertIn(marker, html)
                self.assertNotIn('class="fanz-service-button"', html)

    def test_premium_content_and_monetization(self):
        html = self.render_marketing("Premium")
        for marker in ("Any creator", "unlock price", "images", "videos",
                       "audio", "albums", "eBooks", "audiobooks", "tips", "likes"):
            self.assertIn(marker, html)
        self.assertIn(reverse("account_signup"), html)
