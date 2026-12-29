from django.template import Context, Template
from django.test import SimpleTestCase
from django.urls import reverse

from auctions.templatetags.fanz_service_pages import fanz_service_page


class AIServiceMarketingTests(SimpleTestCase):
    accounts = ("Localization", "autoPoster", "allTags", "Business", "Addons", "Premium", "DieHard")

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
        self.assertEqual(fanz_service_page("AUTOPOSTER", "fr", True),
                         fanz_service_page("autoPoster", "en", True))

    def render_marketing(self, account, language="en"):
        return Template(
            '{% include "auctions/includes/_ai_service_marketing.html" %}'
        ).render(Context({
            "ai_service": fanz_service_page(account, language, True),
            "language": language,
        }))

    def test_autopost_has_no_activation_or_purchase_action(self):
        html = self.render_marketing("autoPoster")
        self.assertIn("5 CR per post — Standard", html)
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
                html = self.render_marketing("autoPoster", language)
                for marker in ("5 CR", "3 CR", "Founder", "CTA", "hashtags"):
                    self.assertIn(marker, html)
                self.assertNotIn('class="fanz-service-button"', html)

    def test_premium_content_and_monetization(self):
        html = self.render_marketing("Premium")
        for marker in ("Any creator", "unlock price", "images", "videos",
                       "audio", "albums", "eBooks", "audiobooks", "tips", "likes"):
            self.assertIn(marker, html)
        self.assertIn(reverse("account_signup"), html)


    def test_alltags_composer_guide_is_localized(self):
        from django.utils.translation import override

        expected = {
            "en": "Promote Everywhere",
            "es": "Promociona en todas partes",
            "pt": "Promova em todos os lugares",
        }

        for language, label in expected.items():
            with self.subTest(language=language):
                with override(language):
                    html = self.render_marketing(
                        "allTags", language
                    )

                self.assertIn(
                    'id="alltags-composer-guide"', html
                )
                self.assertIn(
                    'class="alltags-guide-arrow"', html
                )

                figure = html.split(
                    'id="alltags-composer-guide"', 1
                )[1].split("</figure>", 1)[0]

                heading = {
                    "en": "Getting started",
                    "es": "Cómo empezar",
                    "pt": "Como começar",
                }[language]

                self.assertLess(
                    html.index(f"<h3>{heading}</h3>"),
                    html.index('id="alltags-composer-guide"'),
                )
                self.assertIn(label, figure)
                self.assertIn("#allTags", figure)
                self.assertIn("20 CR", figure)
                self.assertNotIn("<input", figure)
                self.assertNotIn("<form", figure)

    def test_alltags_guide_is_exclusive_to_alltags(self):
        for account in self.accounts:
            if account == "allTags":
                continue

            with self.subTest(account=account):
                self.assertNotIn(
                    'id="alltags-composer-guide"',
                    self.render_marketing(account),
                )


class PublicAutoPosterMarketingTests(SimpleTestCase):

    def render_page(self, language, authenticated, enabled):
        from types import SimpleNamespace
        from unittest.mock import patch

        with patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED":
                    "true" if enabled else "false",
            },
        ):
            return Template(
                '{% include "auctions/includes/_ai_service_marketing.html" %}'
            ).render(Context({
                "ai_service": fanz_service_page(
                    "autoPoster", language, True
                ),
                "language": language,
                "request": SimpleNamespace(
                    user=SimpleNamespace(
                        is_authenticated=authenticated,
                    ),
                ),
            }))

    def test_authenticated_customers_can_open_dashboard(self):
        for language, label in (
            ("en", "Configure AutoPoster"),
            ("es", "Configurar AutoPoster"),
            ("pt", "Configurar AutoPoster"),
        ):
            with self.subTest(language=language):
                html = self.render_page(language, True, True)
                self.assertIn(label, html)
                self.assertIn(reverse("autopost_subscription"), html)
                self.assertIn("24 horas" if language != "en" else "24 hours", html)
                self.assertIn("5 CR", html)
                self.assertIn("3 CR", html)
                self.assertNotIn("Activation Coming Soon", html)

    def test_localized_price_and_back_link(self):
        for language, standard, label in (
            ("en", "5 CR per post — Standard", "FANZ AI Services"),
            ("es", "5 CR por publicación — Estándar", "Servicios FANZ AI"),
            ("pt", "5 CR por publicação — Padrão", "Serviços FANZ AI"),
        ):
            with self.subTest(language=language):
                html = self.render_page(language, True, True)
                self.assertIn(standard, html)
                url = reverse(
                    "public_profile_root", kwargs={"username": "ai"}
                )
                self.assertIn(
                    f'class="fanz-service-back" href="{url}">{label}</a>',
                    html,
                )

    def test_guest_can_signup_or_open_existing_account(self):
        html = self.render_page("en", False, True)
        self.assertIn(reverse("account_signup"), html)
        self.assertIn(reverse("autopost_subscription"), html)
        self.assertIn("Create FANZ account", html)
        self.assertIn("I already have an account", html)

    def test_disabled_gate_preserves_coming_soon(self):
        html = self.render_page("en", True, False)
        self.assertIn("Activation Coming Soon", html)
        self.assertNotIn(reverse("autopost_subscription"), html)
        self.assertNotIn("Configure AutoPoster", html)


    def test_public_getting_started_copy_is_concise(self):
        for language, retained, removed in (
            (
                "en",
                "One automatic post every 24 hours. No upfront payment. Pay only for successful publications.",
                "Choose Friendly,",
            ),
            (
                "es",
                "Una publicación automática cada 24 horas. Sin pago inicial. Paga solo por publicaciones exitosas.",
                "Elige una personalidad,",
            ),
            (
                "pt",
                "Uma publicação automática a cada 24 horas. Sem pagamento inicial. Pague somente por publicações bem-sucedidas.",
                "Escolha uma personalidade,",
            ),
        ):
            with self.subTest(language=language):
                html = self.render_page(language, True, True)
                self.assertIn(retained, html)
                self.assertNotIn(removed, html)


class AutoPosterMarketingConsolidationTests(SimpleTestCase):

    def test_canonical_marketing_profile(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                service = fanz_service_page(
                    "autoPoster", language, True
                )
                self.assertIsNotNone(service)
                self.assertEqual(service["accent"], "autopost")

                self.assertEqual(
                    service,
                    fanz_service_page(
                        "AUTOPOSTER", language, True
                    ),
                )

    def test_old_marketing_namespace_released(self):
        for language in ("en", "es", "pt"):
            self.assertIsNone(
                fanz_service_page("AutoPost", language, True)
            )

    def test_regular_account_does_not_get_marketing(self):
        self.assertIsNone(
            fanz_service_page("autoPoster", "en", False)
        )

    def test_both_ai_menu_links_use_canonical_profile(self):
        url = reverse(
            "public_profile_root",
            kwargs={"username": "autoPoster"},
        )
        old_url = reverse(
            "public_profile_root",
            kwargs={"username": "AutoPost"},
        )

        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                html = Template(
                    '{% include "auctions/includes/_ai_business_dashboard.html" %}'
                ).render(Context({
                    "language": language,
                    "fnr_modules": ["coin", "autopost", "addons", "hosts"],
                    "fnr_url": "/FNR/",
                }))

                self.assertEqual(
                    html.count(f'href="{url}"'), 2
                )

                self.assertNotIn(
                    f'href="{old_url}"', html
                )

                self.assertEqual(
                    html.count("#fnr-program"), 4
                )

    def test_active_application_url_unchanged(self):
        self.assertEqual(
            reverse("autopost_subscription"),
            "/auctions/ai/autopost/",
        )
