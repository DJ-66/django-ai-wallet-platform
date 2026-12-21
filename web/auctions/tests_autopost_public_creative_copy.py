import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from auctions.ai_services.autopost_vision import (
    AutoPostVisionError,
    AutoPostVisionProvider,
    AutoPostPublicVisionProvider,
)
from auctions.ai_services.autopost_pipeline import (
    generate_autopost_draft,
)


@override_settings(
    FANZ_AUTOPOST_VISION_MODEL="gemma4:12b",
    OLLAMA_URL="http://127.0.0.1:11434/api/chat",
)
class PublicCreativeCopyTests(SimpleTestCase):

    tags = ["yoga", "balance", "wellness", "calm", "mindfulness", "selfcare"]

    def response(self, request, title="A moment to breathe", content="The rest can wait."):
        request.return_value.json.return_value = {
            "message": {
                "content": json.dumps({
                    "title": title,
                    "content": content,
                }),
            },
        }

    @patch("auctions.ai_services.autopost_vision.requests.post")
    def test_all_five_personalities_shape_creative_prompt(self, request):
        self.response(request)

        for personality in AutoPostPublicVisionProvider.VOICES:
            with self.subTest(personality=personality):
                provider = AutoPostPublicVisionProvider(
                    personality=personality,
                    hashtags=self.tags,
                )
                result = provider.generate(image_bytes=b"image")

                payload = request.call_args.kwargs["json"]
                prompt = payload["messages"][0]["content"]

                self.assertIn(
                    "Selected personality: " + personality,
                    prompt,
                )
                self.assertIn(
                    "The follower can already see the photograph.",
                    prompt,
                )
                self.assertEqual(payload["options"]["temperature"], 0.8)
                self.assertIs(payload["think"], False)
                self.assertEqual(payload["options"]["num_predict"], 900)
                self.assertEqual(payload["format"], {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["title", "content"],
                    "additionalProperties": False,
                })
                self.assertEqual(result["content"], "The rest can wait.")

    @patch("auctions.ai_services.autopost_vision.requests.post")
    def test_legacy_prompt_and_temperature_preserved(self, request):
        self.response(request, title="A" * 80)

        result = AutoPostVisionProvider().generate(
            image_bytes=b"image",
            context="Legacy creator context",
        )

        payload = request.call_args.kwargs["json"]

        self.assertIn(
            "Describe only visual details supported by the image.",
            payload["messages"][0]["content"],
        )
        self.assertEqual(payload["options"]["temperature"], 0.3)
        self.assertEqual(payload["format"], "json")
        self.assertNotIn("think", payload)
        self.assertEqual(payload["options"]["num_predict"], 900)
        self.assertEqual(len(result["title"]), 80)

    @patch("auctions.ai_services.autopost_vision.requests.post")
    def test_thinking_only_response_remains_rejected(self, request):
        request.return_value.json.return_value = {
            "done_reason": "length",
            "eval_count": 900,
            "message": {
                "thinking": "non-final output",
                "content": "",
            },
        }

        provider = AutoPostPublicVisionProvider(
            personality="friendly",
            hashtags=self.tags,
        )

        with self.assertRaisesRegex(
            AutoPostVisionError, "invalid JSON"
        ):
            provider.generate(image_bytes=b"image")

    @patch("auctions.ai_services.autopost_vision.requests.post")
    def test_public_limits_and_formatting(self, request):
        provider = AutoPostPublicVisionProvider(
            personality="friendly",
            hashtags=self.tags,
        )

        for title, content in [
            ("A" * 61, "Short caption"),
            ("Title", "A" * 301),
            ("Title", "Visit https://example.com"),
            ("Title", "Visit www.example.com"),
            ("Title", "Extra #hashtag"),
            ("Extra #hashtag", "Short caption"),
            ("Title", "Mention @account"),
            ("Title", "First line" + chr(10) + "Second line"),
            ("Title", "First line" + chr(92) + "nSecond line"),
            ("Title", "First line" + chr(13) + "Second line"),
        ]:
            with self.subTest(title=title, content=content):
                self.response(request, title, content)

                with self.assertRaises(AutoPostVisionError):
                    provider.generate(image_bytes=b"image")

    @patch(
        "auctions.ai_services.autopost_pipeline.localize_autopost_draft"
    )
    @patch("auctions.ai_services.autopost_vision.requests.post")
    def test_public_pipeline_preserves_suffix_and_six_tags(
        self, request, localize
    ):
        self.response(request)

        localize.return_value = {
            lang: {
                "title": "A moment to breathe",
                "content": "The rest can wait.",
            }
            for lang in ("en", "es", "pt")
        }

        suffixes = {
            "en": "🌿 Make time for yourself.",
            "es": "🌿 Dedica tiempo a ti.",
            "pt": "🌿 Reserve um tempo para você.",
        }

        reservation = SimpleNamespace(
            status="reserved",
            billing_mode="pay_per_post",
            personality="friendly",
            campaign="",
            destination_url="",
            suffix_translations=suffixes,
        )

        result = generate_autopost_draft(
            reservation=reservation,
            image_bytes=b"image",
            hashtags=self.tags,
        )

        for lang in ("en", "es", "pt"):
            caption = result[lang]["content"]

            self.assertIn(suffixes[lang], caption)
            self.assertEqual(
                caption.split(chr(10) * 2)[-1],
                " ".join("#" + tag for tag in self.tags),
            )
