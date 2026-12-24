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
            "5 CR per post — Standard",
            "3 CR per post — Founder accounts",
            "#allTags",
        ):
            self.assertContains(response, marker)

    def test_localized_autopost_status_and_service_cards(self):
        import re
        from unittest.mock import patch

        for lang, standard, founder, activation, soon in (
            ("en", "5 CR per post — Standard",
             "3 CR per post — Founder accounts",
             "Activation Coming Soon", "Coming Soon"),
            ("es", "5 CR por publicación — Estándar",
             "3 CR por publicación — cuentas Founder",
             "Activación próximamente", "Próximamente"),
            ("pt", "5 CR por publicação — Padrão",
             "3 CR por publicação — contas Founder",
             "Ativação em breve", "Em breve"),
        ):
            for enabled in (False, True):
                with self.subTest(language=lang, enabled=enabled):
                    with patch.dict("os.environ", {
                        "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED":
                            "true" if enabled else "false",
                    }):
                        response = self.client.get("/ai/", {"lang": lang})

                    self.assertContains(response, standard)
                    self.assertContains(response, founder)

                    marker = f'<span class="fab-status">{activation}</span>'

                    if enabled:
                        self.assertNotContains(response, marker)
                    else:
                        self.assertContains(response, marker)

                    html = response.content.decode()
                    top = html.split('id="fab-free-services">', 1)[1]
                    top, paid = top.split('id="fab-paid-services">', 1)
                    paid = paid.split("</section>", 1)[0]

                    cards = re.findall(
                        r'<article class="fab-card">.*?</article>',
                        top, re.S,
                    )
                    self.assertEqual(len(cards), 4)

                    business = [c for c in cards if 'href="/Business/"' in c]
                    addons = [c for c in cards if 'href="/Addons/"' in c]

                    self.assertEqual(len(business), 1)
                    self.assertEqual(len(addons), 1)
                    self.assertIn("100% GRATIS", business[0])
                    self.assertNotIn("100% GRATIS", addons[0])
                    self.assertIn(soon, addons[0])
                    self.assertNotIn('href="/Business/"', paid)
                    self.assertNotIn('href="/Addons/"', paid)
                    self.assertIn('href="/AutoPost/"', paid)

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
