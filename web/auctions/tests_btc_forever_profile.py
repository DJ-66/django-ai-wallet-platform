from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    FeedPost,
    PaymentIntent,
    UserProfile,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_WALL_ENABLED=False,
)
class BTCForeverProfileTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="btc",
        )

        self.profile, _ = UserProfile.objects.get_or_create(
            user=self.user,
        )

        self.profile.is_platform_account = True
        self.profile.display_name = "BTC Forever"
        self.profile.save()

        self.url = reverse("btc_forever")
        self.preview = reverse("btc_forever_preview")


    def test_final_btc_forever_branding(self):
        response = self.client.get(self.url + "?lang=en")
        self.assertEqual(response.status_code, 200)

        for phrase in (
            "Bitcoin Million Blocks Countdown!",
            "The World Forgets. Bitcoin Remembers.",
            "Nice Guys Rarely Make History.",
            "Burn Your Message Into Bitcoin, Now !",
        ):
            self.assertContains(response, phrase)

        self.assertContains(response, "Checkout coming soon")


    def test_final_cta_and_preview_copy_localized(self):
        choices = {
            "en": (
                "Burn Your Message Into Bitcoin, Now !",
                "Here's what your message will look like.",
            ),
            "es": (
                "Graba tu mensaje en Bitcoin, ¡ahora!",
                "Así se verá tu mensaje.",
            ),
            "pt": (
                "Grave sua mensagem no Bitcoin, agora!",
                "Veja como ficará sua mensagem.",
            ),
        }

        before = self.financial_counts()
        message = "The world forgets. Bitcoin remembers."

        for lang, (cta, preview_copy) in choices.items():
            with self.subTest(language=lang):
                response = self.client.get(
                    self.url + "?lang=" + lang
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, escape(cta))

                response = self.client.post(
                    self.preview + "?lang=" + lang,
                    {"message": message, "consent": "yes"},
                )

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["btc_preview"])
                self.assertEqual(response.context["btc_message"], message)
                self.assertContains(response, escape(preview_copy))
                self.assertEqual(self.financial_counts(), before)

    def test_localized_message_inspiration(self):
        for lang in ("en", "es", "pt"):
            with self.subTest(language=lang):
                response = self.client.get(
                    self.url + "?lang=" + lang
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    'id="btc-message-presets"',
                )
                self.assertContains(
                    response,
                    'id="btc-message-inspiration-script"',
                )
                presets = response.context["btc_copy"]["message_presets"]
                self.assertEqual(len(presets), 10)
                self.assertEqual(len(set(presets)), 10)
                for preset in presets:
                    self.assertTrue(
                        1 <= len(preset.encode("utf-8")) <= 75
                    )

    def test_edited_inspiration_remains_preview_only(self):
        before = self.financial_counts()
        edited = "My own words. My own piece of history."

        response = self.client.post(
            self.preview + "?lang=en",
            {"message": edited, "consent": "yes"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["btc_message"], edited)
        self.assertEqual(self.financial_counts(), before)

    def financial_counts(self):
        return (
            BTCForeverOrder.objects.count(),
            BTCForeverPublication.objects.count(),
            PaymentIntent.objects.count(),
        )

    def test_official_profile_contains_product_and_posts(self):
        FeedPost.objects.create(
            user=self.user,
            content="BTC official announcements",
            is_public=True,
        )

        response = self.client.get(self.url + "?lang=en")

        self.assertEqual(response.status_code, 200)

        self.assertTemplateUsed(
            response,
            "auctions/public_profile.html",
        )

        self.assertEqual(response.context["profile_user"], self.user)
        self.assertContains(response, "BTC official announcements")
        self.assertContains(response, 'id="btc-bitfeed-panel"')
        self.assertContains(response, 'id="btc-message"')
        self.assertContains(response, "Checkout coming soon")
        self.assertContains(response, 'id="btc-bitfeed-frame"')
        self.assertContains(response, 'src="https://bitfeed.fanz.to/"')
        self.assertContains(response, "Waiting for live block data")
        self.assertNotContains(response, "120,939")
        self.assertNotContains(response, "879,061")
        self.assertNotContains(response, "Illustrative data")
        self.assertContains(response, "btc-pay-btc")
        self.assertContains(response, "btc-pay-doge")
        self.assertContains(response, "btc-pay-sui")

        body = response.content.decode(response.charset)

        markers = (
            'class="profile-public-card"',
            'id="btc-forever-product"',
            'id="btc-bitfeed-panel"',
            'class="btc-panel btc-countdown-panel"',
            'class="btc-banner"',
            'id="btc-message"',
            'class="btc-payment-options"',
            "BTC official announcements",
        )

        positions = [body.index(marker) for marker in markers]

        self.assertEqual(positions, sorted(positions))

    def test_official_lowercase_and_legacy_urls(self):
        for url in ("/btc/", "/auctions/u/btc/"):
            with self.subTest(url=url):
                response = self.client.get(url + "?lang=pt")

                self.assertRedirects(
                    response,
                    self.url + "?lang=pt",
                    status_code=301,
                    fetch_redirect_response=False,
                )

    def test_profile_preview_has_no_financial_side_effect(self):
        before = self.financial_counts()

        response = self.client.post(
            self.preview + "?lang=en",
            {
                "message": "Hello from Paraguay.",
                "consent": "yes",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["btc_preview"])
        self.assertEqual(response.context["profile_user"], self.user)

        self.assertTemplateUsed(
            response,
            "auctions/public_profile.html",
        )

        self.assertContains(
            response,
            escape("Here's what your message will look like."),
        )
        self.assertEqual(self.financial_counts(), before)

    def test_invalid_utf8_boundary_and_csrf_protection(self):
        before = self.financial_counts()

        response = self.client.post(
            self.preview + "?lang=en",
            {
                "message": "é" * 38,
                "consent": "yes",
            },
        )

        self.assertEqual(response.status_code, 400)

        self.assertContains(
            response,
            "Enter a valid message",
            status_code=400,
        )

        protected_client = Client(enforce_csrf_checks=True)

        response = protected_client.post(
            self.preview,
            {"message": "Test", "consent": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.financial_counts(), before)

    @override_settings(BTC_FOREVER_ENABLED=False)
    def test_disabled_feature_preserves_ordinary_profile(self):
        response = self.client.get("/btc/?lang=en")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="btc-bitfeed-panel"')
        self.assertNotContains(response, 'id="btc-message"')

    def test_nonplatform_btc_cannot_host_embedded_product(self):
        self.profile.is_platform_account = False
        self.profile.save(update_fields=["is_platform_account"])

        standalone = self.client.get(self.url + "?lang=en")

        self.assertTemplateUsed(
            standalone,
            "auctions/btc_forever.html",
        )

        ordinary = self.client.get("/btc/?lang=en")

        self.assertEqual(ordinary.status_code, 200)
        self.assertNotContains(ordinary, 'id="btc-bitfeed-panel"')

    def test_countdown_waits_for_real_data_in_all_languages(self):
        messages = {
            "en": "Waiting for live block data",
            "es": "Esperando datos de bloques en vivo",
            "pt": "Aguardando dados de blocos ao vivo",
        }

        for code, marker in messages.items():
            with self.subTest(language=code):
                response = self.client.get(
                    self.url + "?lang=" + code,
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, marker)
                self.assertContains(
                    response, 'id="btc-live-height">—</strong>'
                )
                self.assertNotIn(
                    "btc_demo_height", response.context
                )

    def test_unrelated_profile_remains_unchanged(self):
        other = get_user_model().objects.create_user(
            username="otherprofile",
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": other.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="btc-bitfeed-panel"')
        self.assertNotContains(response, 'id="btc-message"')

    def test_ui_v2_official_profile_is_compact(self):
        viewer = get_user_model().objects.create_user(
            username="btc_ui_viewer",
        )
        self.client.force_login(viewer)

        response = self.client.get(self.url + "?lang=en")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, 'class="profile-stats"'
        )
        self.assertNotContains(
            response, 'class="profile-compact-actions"'
        )
        self.assertContains(
            response, 'class="profile-public-card"'
        )
        self.assertContains(
            response, 'id="btc-bitfeed-frame"'
        )

    def test_ui_v2_ordinary_profile_keeps_social_header(self):
        viewer = get_user_model().objects.create_user(
            username="ordinary_ui_viewer",
        )
        other = get_user_model().objects.create_user(
            username="ordinary_ui_creator",
        )

        self.client.force_login(viewer)

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": other.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, 'class="profile-stats"'
        )
        self.assertContains(
            response, 'class="profile-compact-actions"'
        )
        self.assertNotContains(
            response, 'id="btc-bitfeed-frame"'
        )

    @override_settings(BTC_FOREVER_ENABLED=False)
    def test_ui_v2_disabled_storefront_keeps_social_header(self):
        response = self.client.get("/btc/?lang=en")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, 'class="profile-stats"'
        )
        self.assertNotContains(
            response, 'id="btc-bitfeed-frame"'
        )

    def test_ui_v2_localized_wall_headings(self):
        choices = {
            "en": ("Message", "Block", "# of Tx"),
            "es": ("Mensaje", "Bloque", "# de Tx"),
            "pt": ("Mensagem", "Bloco", "# de Tx"),
        }

        for lang, headings in choices.items():
            with self.subTest(language=lang):
                response = self.client.get(
                    self.url + "?lang=" + lang
                )
                self.assertEqual(response.status_code, 200)

                for heading in (*headings, "TxID"):
                    self.assertContains(
                        response,
                        '<th scope="col">' + heading + '</th>',
                    )

                self.assertContains(
                    response,
                    '<td colspan="4" class="btc-table-empty">',
                )
                self.assertNotContains(
                    response, "min-width: 180px"
                )

    def test_ui_v2_checkout_buttons_stay_disabled(self):
        from html.parser import HTMLParser

        class PaymentButtons(HTMLParser):
            def __init__(self):
                super().__init__()
                self.buttons = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)

                if tag == "button":
                    if any(
                        cls.startswith("btc-pay-")
                        for cls in attrs.get("class", "").split()
                    ):
                        self.buttons.append(attrs)

        before = self.financial_counts()
        response = self.client.get(self.url + "?lang=en")

        parser = PaymentButtons()
        parser.feed(response.content.decode(response.charset))

        self.assertEqual(len(parser.buttons), 3)

        for button in parser.buttons:
            self.assertIn("disabled", button)
            self.assertEqual(button["type"], "button")

        self.assertContains(response, "$7 USD")
        self.assertEqual(self.financial_counts(), before)

    def test_ui_v2_initial_preview_has_return_anchor(self):
        response = self.client.get(self.url + "?lang=en")

        self.assertContains(
            response,
            'action="' + self.preview +
            '?lang=en#btc-preview-button"',
        )

        self.assertNotContains(
            response, 'id="btc-preview-scroll-script"'
        )
        self.assertNotContains(
            response, 'id="btc-preview-result"'
        )

    def test_ui_v2_successful_preview_returns_to_button(self):
        before = self.financial_counts()

        response = self.client.post(
            self.preview + "?lang=en",
            {
                "message": "The world forgets. Bitcoin remembers.",
                "consent": "yes",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["btc_preview"])
        self.assertTrue(response.context["btc_consent"])

        self.assertContains(
            response, 'id="btc-preview-scroll-script"'
        )
        self.assertContains(
            response, 'id="btc-preview-result"'
        )

        body = response.content.decode(response.charset)

        self.assertLess(
            body.index('id="btc-preview-button"'),
            body.index('id="btc-preview-result"'),
        )

        self.assertLess(
            body.index('id="btc-preview-result"'),
            body.index('class="btc-price"'),
        )

        self.assertEqual(self.financial_counts(), before)

    def test_ui_v2_invalid_preview_returns_to_button(self):
        before = self.financial_counts()

        response = self.client.post(
            self.preview + "?lang=en",
            {"message": "é" * 38, "consent": "yes"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.context["btc_error"])

        self.assertContains(
            response,
            'id="btc-preview-scroll-script"',
            status_code=400,
        )
        self.assertContains(
            response,
            'id="btc-preview-result"',
            status_code=400,
        )

        self.assertEqual(self.financial_counts(), before)


    def test_commercial_privacy_warning_beside_preview(self):
        before = self.financial_counts()

        for lang in ("en", "es", "pt"):
            with self.subTest(language=lang):
                response = self.client.get(self.url + "?lang=" + lang)

                self.assertEqual(response.status_code, 200)

                body = response.content.decode(response.charset)

                self.assertContains(response, 'class="btc-preview-row"')
                self.assertContains(
                    response,
                    'id="btc-privacy"',
                    count=1,
                )

                self.assertRegex(
                    body,
                    r'(?s)<div class="btc-preview-row">\s*'
                    r'<button[^>]*id="btc-preview-button"[^>]*>'
                    r'.*?</button>\s*'
                    r'<p id="btc-privacy">.*?</p>\s*</div>',
                )

                self.assertContains(
                    response,
                    'aria-describedby="btc-byte-feedback btc-privacy"',
                )

                self.assertLess(
                    body.index('id="btc-consent"'),
                    body.index('class="btc-preview-row"'),
                )

                self.assertContains(
                    response,
                    escape(response.context["btc_copy"]["privacy"]),
                )

                if lang == "en":
                    self.assertContains(
                        response,
                        "Do NOT include private or sensitive personal info.",
                    )

        self.assertEqual(self.financial_counts(), before)
