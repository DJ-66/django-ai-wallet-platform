from django.contrib.auth import get_user_model
from django.test import TestCase

from auctions.models import UserProfile


class AIBusinessDashboardTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()

        cls.ai = User.objects.create_user(username="AI")
        profile, _ = UserProfile.objects.get_or_create(user=cls.ai)
        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])

        cls.creator = User.objects.create_user(
            username="businesscreator"
        )
        UserProfile.objects.get_or_create(user=cls.creator)

    def test_public_dashboard(self):
        response = self.client.get("/ai/", {"lang": "en"})

        self.assertEqual(response.status_code, 200)

        for marker in (
            "fanz-digital-equalizer",
            "AI for the People",
            "100% GRATIS",
            "fanz-ai-business",
            "AutoPost Pro",
            "5 CR per post",
            "3 CR per post — Founder accounts",
            "#allTags",
        ):
            self.assertContains(response, marker)

    def test_localized_equalizer(self):
        for lang, heading in (
            ("en", "AI for the People"),
            ("es", "IA para la Gente"),
            ("pt", "IA para o Povo"),
        ):
            with self.subTest(language=lang):
                response = self.client.get(
                    "/ai/", {"lang": lang}
                )
                self.assertContains(response, heading)

    def test_dashboard_excluded_from_regular_profiles(self):
        response = self.client.get("/businesscreator/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, 'id="fanz-digital-equalizer"'
        )
        self.assertNotContains(
            response, 'id="fanz-ai-business"'
        )

    def test_authenticated_dashboard(self):
        self.client.force_login(self.creator)
        response = self.client.get("/ai/")
        self.assertContains(
            response, 'id="fanz-ai-business"'
        )


    def test_public_service_destinations(self):
        User = get_user_model()

        names = (
            "AutoPost", "allTags", "Business",
            "Localization", "Addons",
            "Premium", "DieHard",
        )

        for name in names:
            user = User.objects.create_user(username=name)
            profile, _ = UserProfile.objects.get_or_create(
                user=user
            )
            profile.is_platform_account = True
            profile.is_official = True
            profile.bio = "Coming Soon"
            profile.save()

        for lang in ("en", "es", "pt"):
            response = self.client.get(
                "/ai/", {"lang": lang}
            )
            self.assertEqual(response.status_code, 200)

            for name in names:
                with self.subTest(language=lang, service=name):
                    self.assertContains(
                        response, f'href="/{name}/"'
                    )

                    destination = self.client.get(
                        f"/{name}/", {"lang": lang}
                    )

                    self.assertEqual(
                        destination.status_code, 200
                    )

    def test_ai_canonical_address(self):
        response = self.client.get("/ai/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "fanz-ai-business")
        self.assertContains(response, "@AI")

    def test_ai_capitalization_variants(self):
        for path in ("/AI/", "/Ai/", "/aI/"):
            with self.subTest(path=path):
                response = self.client.get(path, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.redirect_chain,
                    [("/ai/", 301)],
                )
                self.assertContains(
                    response, "fanz-ai-business"
                )

    def test_ai_slashless_addresses(self):
        for path in ("/ai", "/AI", "/Ai", "/aI"):
            with self.subTest(path=path):
                response = self.client.get(path, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.request["PATH_INFO"], "/ai/"
                )
                self.assertContains(
                    response, "fanz-ai-business"
                )

    def test_ai_redirect_preserves_language(self):
        for lang, heading in (
            ("en", "AI for the People"),
            ("es", "IA para la Gente"),
            ("pt", "IA para o Povo"),
        ):
            with self.subTest(language=lang):
                response = self.client.get(
                    "/AI/", {"lang": lang}, follow=True
                )
                self.assertEqual(
                    response.redirect_chain,
                    [(f"/ai/?lang={lang}", 301)],
                )
                self.assertContains(response, heading)

    def test_ai_navigation_canonical(self):
        response = self.client.get("/ai/")
        self.assertContains(response, 'href="/ai/"')

    def test_existing_ai_routes_preserved(self):
        from django.urls import resolve, reverse
        from auctions import views_ai

        self.assertEqual(reverse("ai_home"), "/ai/")
        self.assertEqual(
            reverse("companion_list"), "/auctions/ai/"
        )
        self.assertIs(
            resolve("/auctions/ai/").func,
            views_ai.companion_list,
        )
        self.assertIs(
            resolve("/ai/chat/1/").func,
            views_ai.ai_conversation,
        )
        self.assertIs(
            resolve("/ai/start/example/").func,
            views_ai.start_companion_chat,
        )

    def test_guest_ai_search_destination(self):
        from django.urls import reverse

        for query in ("AI", "IA", "artificial intelligence"):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("fanz_search"),
                    {"q": query},
                )

                self.assertEqual(response.status_code, 200)

                rows = [
                    row for row in response.context[
                        "search_groups"
                    ]["destinations"]
                    if row["id"] == "ai"
                ]

                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["url"], "/ai/")

    def test_authenticated_ai_search_destination(self):
        from django.urls import reverse

        self.client.force_login(self.creator)

        response = self.client.get(
            reverse("fanz_search"),
            {"q": "AI"},
        )

        self.assertEqual(response.status_code, 200)

        rows = [
            row for row in response.context[
                "search_groups"
            ]["destinations"]
            if row["id"] == "ai"
        ]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "/ai/")
