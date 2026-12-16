"""CUT-08: Scoped Gemma 4 DM thinking control."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from auctions import views
from auctions.ai_services.ai_providers import DeepSeekLocalProvider


@override_settings(
    OLLAMA_URL="http://synthetic-ollama.invalid/api/chat",
    OLLAMA_MODEL="gemma4:12b",
)
class Gemma4DMThinkingTests(SimpleTestCase):

    def provider_response(self, text):
        response = Mock()
        response.json.return_value = {
            "message": {"content": text}
        }
        return response

    def test_default_provider_payload_unchanged(self):
        with patch(
            "auctions.ai_services.ai_providers.requests.post",
            return_value=self.provider_response("Synthetic reply"),
        ) as post:
            DeepSeekLocalProvider().generate_reply(
                "Synthetic prompt",
                [],
                num_predict=80,
            )

        payload = post.call_args.kwargs["json"]
        self.assertNotIn("think", payload)
        self.assertEqual(payload["options"]["num_predict"], 80)

    def test_explicit_thinking_control(self):
        with patch(
            "auctions.ai_services.ai_providers.requests.post",
            return_value=self.provider_response("Synthetic reply"),
        ) as post:
            DeepSeekLocalProvider().generate_reply(
                "Synthetic prompt",
                [],
                num_predict=55,
                think=False,
            )

        payload = post.call_args.kwargs["json"]
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"]["num_predict"], 55)

    def generate_dm(self, model, language, question, reply):
        fan = SimpleNamespace(username="synthetic_fan")
        influencer = SimpleNamespace(username="synthetic_creator")

        memory = SimpleNamespace(
            fan_status=False,
            relationship_tier="Visitor",
            relationship_score=0,
            conversation_count=0,
            total_tip_credits=0,
            total_unlocks=0,
        )

        message = SimpleNamespace(
            sender=fan,
            body=question,
        )

        conversation = Mock()

        recent = conversation.messages.select_related.return_value
        recent.filter.return_value.order_by.return_value = [
            message
        ]

        latest = conversation.messages.filter.return_value
        latest.order_by.return_value.first.return_value = message

        with override_settings(OLLAMA_MODEL=model), patch(
            "auctions.views.AICreatorMemory.objects.get_or_create",
            return_value=(memory, False),
        ), patch(
            "auctions.views.AIFanMemoryNote.objects.filter"
        ) as notes, patch(
            "auctions.views.ai_log"
        ), patch(
            "auctions.ai_services.ai_providers.requests.post",
            return_value=self.provider_response(reply),
        ) as post:

            notes.return_value.order_by.return_value = []

            actual = views.generate_ai_dm_reply(
                fan=fan,
                influencer=influencer,
                conversation=conversation,
                language=language,
            )

        post.assert_called_once()
        payload = post.call_args.kwargs["json"]

        self.assertEqual(payload["model"], model)
        self.assertEqual(payload["options"]["num_predict"], 55)
        self.assertIn(question, payload["messages"][0]["content"])

        return actual, payload

    def test_gemma4_dm_en_es_pt(self):
        cases = (
            ("en", "Can you help me?", "Of course!"),
            ("es", "¿Puedes ayudarme?", "¡Por supuesto!"),
            ("pt", "Você pode me ajudar?", "Com certeza!"),
        )

        for language, question, reply in cases:
            with self.subTest(language=language):
                actual, payload = self.generate_dm(
                    "gemma4:12b", language, question, reply
                )

                self.assertEqual(actual, reply)
                self.assertIs(payload["think"], False)

    def test_other_models_preserve_existing_payload(self):
        for model in ("gemma3:latest", "deepseek-r1:14b"):
            with self.subTest(model=model):
                actual, payload = self.generate_dm(
                    model,
                    "en",
                    "Can you help me?",
                    "Of course!",
                )

                self.assertEqual(actual, "Of course!")
                self.assertNotIn("think", payload)

    def test_existing_empty_reply_fallback_preserved(self):
        actual, payload = self.generate_dm(
            "gemma4:12b",
            "en",
            "Can you help me?",
            "",
        )

        self.assertEqual(actual, "Hey 💎 I’m here with you.")
        self.assertIs(payload["think"], False)
