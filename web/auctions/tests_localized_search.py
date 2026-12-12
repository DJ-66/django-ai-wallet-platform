from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from auctions.models import UserProfile, UserProfileTranslation
from auctions.fanz_search import _search_users


class LocalizedSearchTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="KYRA"
        )
        cls.profile, _ = UserProfile.objects.get_or_create(
            user=cls.user
        )
        cls.profile.display_name = "KYRA — Dark Techno DJ"
        cls.profile.bio = "Electronic music creator."
        cls.profile.save()

        UserProfileTranslation.objects.create(
            profile=cls.profile,
            language="es",
            display_name="KYRA — DJ de Techno Oscuro",
            bio="Creadora de música electrónica.",
            bank_payment_notes="UniquePaymentMarker",
        )

        UserProfileTranslation.objects.create(
            profile=cls.profile,
            language="pt",
            display_name="KYRA — DJ de Techno Sombrio",
            bio="Criadora de música eletrônica.",
        )

    def matching_users(self, query, language="en"):
        return [
            row for row in _search_users(
                query, 20, language=language
            )
            if row["id"] == self.user.pk
        ]

    def test_original_name_search(self):
        self.assertEqual(
            len(self.matching_users("Dark Techno DJ")), 1
        )

    def test_spanish_name_search(self):
        self.assertEqual(
            len(self.matching_users("DJ de Techno Oscuro")), 1
        )

    def test_portuguese_name_search(self):
        self.assertEqual(
            len(self.matching_users("DJ de Techno Sombrio")), 1
        )

    def test_translated_bio_search(self):
        for query in (
            "Creadora de música electrónica",
            "Criadora de música eletrônica",
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    len(self.matching_users(query)), 1
                )

    def test_cross_language_presentation(self):
        for language, expected in (
            ("en", "KYRA — Dark Techno DJ"),
            ("es", "KYRA — DJ de Techno Oscuro"),
            ("pt", "KYRA — DJ de Techno Sombrio"),
        ):
            with self.subTest(language=language):
                rows = self.matching_users(
                    "DJ de Techno Oscuro", language
                )
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["display_name"], expected)
                self.assertEqual(rows[0]["subtitle"], expected)
                self.assertEqual(rows[0]["title"], "@KYRA")

    def test_blank_translation_fallback(self):
        UserProfileTranslation.objects.filter(
            profile=self.profile,
            language="es",
        ).update(display_name="")

        rows = self.matching_users("KYRA", "es")
        self.assertEqual(
            rows[0]["display_name"],
            "KYRA — Dark Techno DJ",
        )

    def test_duplicate_results_prevented(self):
        self.assertEqual(
            len(self.matching_users("KYRA")), 1
        )

    def test_payment_notes_not_searchable(self):
        self.assertEqual(
            self.matching_users("UniquePaymentMarker"), []
        )

    def test_username_ranking_preserved(self):
        rows = self.matching_users("KYRA")
        self.assertEqual(rows[0]["score"], 100)
        self.assertEqual(rows[0]["match_reason"], "username")

    def test_anonymous_localized_search(self):
        response = self.client.get(
            reverse("fanz_search"),
            {
                "q": "DJ de Techno Oscuro",
                "lang": "pt",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "KYRA — DJ de Techno Sombrio"
        )
        self.assertContains(response, "@KYRA")
