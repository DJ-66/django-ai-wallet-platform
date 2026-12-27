from datetime import timedelta
from unittest.mock import Mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .content_localization import (
    fingerprint,
    process_source,
    source_fields,
)
from .models import BusinessContentTranslation, BusinessListing


class BusinessLocalizationV11Tests(TestCase):

    @classmethod
    def setUpTestData(cls):

        cls.business = BusinessListing.objects.create(
            name="FANZ Localization Proof",
            slug="fanz-localization-proof",
            industry=BusinessListing.INDUSTRY_GROUPS_CLUBS,
            description="Original English meeting description.",
            is_active=True,
            is_claimed=True,
        )

        cls.translations = {
            "en": "English community meeting proof.",
            "es": "Prueba de reunión comunitaria española.",
            "pt": "Prova de encontro comunitário brasileiro.",
        }

        for language, text in cls.translations.items():
            BusinessContentTranslation.objects.create(
                business=cls.business,
                language=language,
                source_hash=fingerprint(source_fields(cls.business)),
                source_updated_at=cls.business.updated_at,
                translated_fields={"description": text},
                is_complete=True,
            )

    def make_retry_listing(self, language="pt"):

        business = BusinessListing.objects.create(
            name=f"FANZ Retry Proof {language}",
            industry=BusinessListing.INDUSTRY_GROUPS_CLUBS,
            description=(
                "Meet on the 2nd and 4th Wednesdays "
                "from 6:30 to 8:30."
            ),
            is_active=True,
        )

        row = BusinessContentTranslation.objects.create(
            business=business,
            language=language,
            source_hash=fingerprint(source_fields(business)),
            source_updated_at=business.updated_at,
            translated_fields={},
            is_complete=False,
            attempt_count=3,
            last_error_type="ValueError",
            next_retry_at=timezone.now() - timedelta(minutes=1),
        )

        return business, row

    def test_guest_language_selection_uses_ready_cache(self):

        path = reverse(
            "businesses:detail",
            args=[self.business.slug],
        )

        before = list(
            self.business.content_translations
            .order_by("language")
            .values()
        )

        for language, expected in self.translations.items():

            with self.subTest(language=language):

                response = self.client.get(
                    path,
                    {"lang": language},
                    HTTP_ACCEPT_LANGUAGE="en",
                )

                self.assertEqual(response.status_code, 200)

                self.assertFalse(
                    response.wsgi_request.user.is_authenticated
                )

                self.assertContains(response, expected)

                for other_language, other_text in self.translations.items():
                    if other_language != language:
                        self.assertNotContains(response, other_text)

                self.assertContains(
                    response,
                    'class="fanz-biz-event-share"',
                )

                self.assertContains(
                    response,
                    "https://wa.me/?text=",
                )

        self.assertEqual(
            before,
            list(
                self.business.content_translations
                .order_by("language")
                .values()
            ),
        )

    def test_incomplete_cache_uses_original_without_writing(self):

        row = self.business.content_translations.get(
            language="pt"
        )

        row.is_complete = False
        row.save(update_fields=["is_complete"])

        response = self.client.get(
            reverse(
                "businesses:detail",
                args=[self.business.slug],
            ),
            {"lang": "pt"},
            HTTP_ACCEPT_LANGUAGE="en",
        )

        self.assertContains(
            response,
            self.business.description,
        )

        self.assertNotContains(
            response,
            self.translations["pt"],
        )

        row.refresh_from_db()

        self.assertFalse(row.is_complete)

    def test_valid_portuguese_first_attempt_needs_no_retry(self):

        business, row = self.make_retry_listing()

        valid = (
            "Encontros na 2ª e 4ª quartas-feiras "
            "das 6:30 às 8:30."
        )

        provider = Mock()

        provider.generate_reply.return_value = valid

        self.assertEqual(
            process_source(
                business,
                "pt",
                provider=provider,
            ),
            "translated",
        )

        self.assertEqual(
            provider.generate_reply.call_count,
            1,
        )

        row.refresh_from_db()

        self.assertTrue(row.is_complete)
        self.assertEqual(row.attempt_count, 0)

    def test_portuguese_retry_recovers_numeric_mismatch(self):

        business, row = self.make_retry_listing()

        original = business.description

        valid = (
            "Encontros na 2ª e 4ª quartas-feiras "
            "das 6:30 às 8:30."
        )

        provider = Mock()

        provider.generate_reply.side_effect = [
            "Encontros na segunda e quarta semana.",
            valid,
        ]

        result = process_source(
            business,
            "pt",
            provider=provider,
        )

        self.assertEqual(result, "translated")
        self.assertEqual(provider.generate_reply.call_count, 2)

        retry_prompt = provider.generate_reply.call_args.args[0]

        self.assertIn(
            "Preserve every numeric literal exactly",
            retry_prompt,
        )

        row.refresh_from_db()
        business.refresh_from_db()

        self.assertTrue(row.is_complete)
        self.assertEqual(row.attempt_count, 0)
        self.assertIsNone(row.next_retry_at)
        self.assertEqual(row.last_error_type, "")
        self.assertEqual(
            row.translated_fields,
            {"description": valid},
        )
        self.assertEqual(business.description, original)

    def test_portuguese_retry_rejects_changed_numeric_facts(self):

        business, row = self.make_retry_listing()

        provider = Mock()

        provider.generate_reply.side_effect = [
            "Encontros durante a semana.",
            "Encontros na 2ª e 4ª semana das 7:30 às 9:30.",
        ]

        self.assertEqual(
            process_source(
                business,
                "pt",
                provider=provider,
            ),
            "retry",
        )

        self.assertEqual(provider.generate_reply.call_count, 2)

        row.refresh_from_db()

        self.assertFalse(row.is_complete)
        self.assertEqual(row.translated_fields, {})
        self.assertEqual(row.attempt_count, 4)
        self.assertEqual(row.last_error_type, "ValueError")
        self.assertGreater(row.next_retry_at, timezone.now())

    def test_spanish_numeric_failure_does_not_use_pt_retry(self):

        business, row = self.make_retry_listing("es")

        provider = Mock()

        provider.generate_reply.return_value = (
            "Reuniones durante la semana."
        )

        self.assertEqual(
            process_source(
                business,
                "es",
                provider=provider,
            ),
            "retry",
        )

        self.assertEqual(provider.generate_reply.call_count, 1)

        row.refresh_from_db()

        self.assertFalse(row.is_complete)
        self.assertEqual(row.attempt_count, 4)
