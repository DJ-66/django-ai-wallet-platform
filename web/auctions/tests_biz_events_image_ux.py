from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import translation


class BizEventsImageUXTests(SimpleTestCase):
    template = "includes/_landscape_cover_hint.html"

    def test_cover_guidance_all_supported_languages(self):
        messages = {
            "en": "Landscape images work best",
            "es": "Las imágenes horizontales se ven mejor",
            "pt": "Imagens horizontais ficam melhores",
        }

        for language, expected in messages.items():
            with self.subTest(language=language):
                with translation.override(language):
                    html = render_to_string(self.template)

                self.assertIn(expected, html)
                self.assertIn("1600 × 1000", html)
                self.assertIn("16:10", html)

    def test_cover_guidance_respects_explicit_language(self):
        with translation.override("en"):
            html = render_to_string(
                self.template,
                {
                    "request": SimpleNamespace(GET={"lang": "es"}),
                    "language": "en",
                },
            )

        self.assertIn("Las imágenes horizontales", html)
        self.assertNotIn("Landscape images work best", html)
