from django.contrib.auth import get_user_model
from django.test import TestCase

from auctions.models import (
    UserProfile,
    UserProfileTranslation,
)


class ProfileDisplayNameLocalizationTests(TestCase):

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
        )

        UserProfileTranslation.objects.create(
            profile=cls.profile,
            language="pt",
            display_name="KYRA — DJ de Techno Sombrio",
            bio="Criadora de música eletrônica.",
        )

    def test_public_localized_identity(self):
        for lang, name, bio in (
            (
                "en",
                "KYRA — Dark Techno DJ",
                "Electronic music creator.",
            ),
            (
                "es",
                "KYRA — DJ de Techno Oscuro",
                "Creadora de música electrónica.",
            ),
            (
                "pt",
                "KYRA — DJ de Techno Sombrio",
                "Criadora de música eletrônica.",
            ),
        ):
            with self.subTest(language=lang):
                response = self.client.get(
                    "/KYRA/", {"lang": lang}
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, name)
                self.assertContains(response, bio)
                self.assertContains(response, "@KYRA")

    def test_empty_translation_preserves_original(self):
        UserProfileTranslation.objects.filter(
            profile=self.profile,
            language="es",
        ).update(display_name="", bio="")

        response = self.client.get(
            "/KYRA/", {"lang": "es"}
        )

        self.assertContains(
            response, "KYRA — Dark Techno DJ"
        )
        self.assertContains(
            response, "Electronic music creator."
        )

    def test_localization_does_not_rename_account(self):
        self.client.get("/KYRA/", {"lang": "es"})

        self.user.refresh_from_db()
        self.profile.refresh_from_db()

        self.assertEqual(self.user.username, "KYRA")
        self.assertEqual(
            self.profile.display_name,
            "KYRA — Dark Techno DJ",
        )
