from django.contrib.auth import get_user_model
from django.test import TestCase
from auctions.models import FounderAccount, UserProfile


class FNRProgramTests(TestCase):
    def setUp(self):
        self.ai = get_user_model().objects.create_user(username="AI")
        p, _ = UserProfile.objects.get_or_create(user=self.ai)
        p.is_platform_account = True
        p.save(update_fields=["is_platform_account"])

    def test_four_modules_and_program_links(self):
        page = self.client.get("/ai/", {"lang": "en"})
        self.assertContains(page, 'id="fnr-modules"')
        self.assertContains(page, "💵🏭 FANZ Node Runner (FNR)")
        self.assertContains(page, "Custom SUI Alt/Meme Coin")
        self.assertContains(page, "FNR Program", count=4)
        self.assertContains(page, '/FNR/?lang=en#fnr-program', count=4)
        self.assertContains(page, "payouts are not yet enabled")

    def test_unassigned_fnr_program_is_read_only(self):
        default_page = self.client.get("/FNR/")
        language = getattr(
            default_page.wsgi_request, "LANGUAGE_CODE", "en"
        ).lower().split("-")[0]
        headings = {
            "en": "Founder Signup",
            "es": "Registro Founder",
            "pt": "Cadastro Founder",
        }
        self.assertContains(
            default_page, headings.get(language, headings["en"])
        )

        page = self.client.get("/FNR/", {"lang": "en"})
        self.assertContains(page, "💵🏭 FANZ Node Runner (FNR)")
        self.assertContains(page, "Founder Signup")
        self.assertContains(page, "Non-Founder — One-Year Sponsorship")
        self.assertContains(page, "Mentor Program")
        self.assertFalse(get_user_model().objects.filter(username__iexact="fnr").exists())
        self.assertFalse(FounderAccount.objects.filter(handle__iexact="fnr").exists())
        self.assertEqual(self.client.post("/FNR/").status_code, 405)

    def test_regular_fnr_account_is_not_overridden(self):
        user = get_user_model().objects.create_user(username="FNR")
        p, _ = UserProfile.objects.get_or_create(user=user)
        p.is_platform_account = False
        p.save(update_fields=["is_platform_account"])
        page = self.client.get("/FNR/")
        self.assertNotContains(page, 'id="fnr-program"')
        dashboard = self.client.get("/ai/")
        self.assertNotContains(dashboard, 'href="/FNR/?lang=')

    def test_fnr_modules_and_program_localized(self):
        for lang in ("es", "pt"):
            page = self.client.get("/ai/", {"lang": lang})
            self.assertContains(page, "Programa FNR", count=4)
            self.assertContains(page, "50/50")
            program = self.client.get("/FNR/", {"lang": lang})
            self.assertContains(program, 'id="fnr-program"')
