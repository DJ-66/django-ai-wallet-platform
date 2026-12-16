import re
from html import unescape
from urllib.parse import urlsplit, parse_qs

from django.conf import settings
from django.contrib.sites.models import Site
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from allauth.socialaccount.models import SocialApp


@override_settings(ALLOWED_HOSTS=["testserver"])
class GoogleSingleClickTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        site, _ = Site.objects.update_or_create(
            pk=settings.SITE_ID,
            defaults={"domain": "testserver", "name": "FANZ Test"},
        )
        app = SocialApp.objects.create(
            provider="google",
            name="Qualification only",
            client_id="synthetic-client-id",
            secret="synthetic-secret",
        )
        app.sites.add(site)
        Site.objects.clear_cache()

    def check_flow(self, page, language):
        client = Client(enforce_csrf_checks=True)

        response = client.get(
            page, secure=True,
            HTTP_ACCEPT_LANGUAGE=language,
        )
        self.assertEqual(response.status_code, 200)

        html = response.content.decode()
        form = re.search(
            r'<form\b[^>]*class="google-login-form"[^>]*>.*?</form>',
            html, re.S,
        )
        self.assertIsNotNone(form)

        markup = form.group()
        self.assertIn('method="post"', markup)
        self.assertIn('type="submit"', markup)

        action = unescape(
            re.search(r'action="([^"]+)"', markup)[1]
        )
        token = re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"',
            markup
        )[1]

        self.assertEqual(
            urlsplit(action).path, reverse("google_login")
        )

        result = client.post(
            action,
            {"csrfmiddlewaretoken": token},
            secure=True,
            HTTP_REFERER="https://testserver" + page,
        )

        self.assertEqual(result.status_code, 302)
        destination = urlsplit(result["Location"])

        self.assertEqual(destination.scheme, "https")
        self.assertEqual(destination.hostname, "accounts.google.com")
        self.assertTrue(parse_qs(destination.query).get("state"))

    def test_login_en_es_pt(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                self.check_flow(reverse("account_login"), language)

    def test_signup_en_es_pt(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                self.check_flow(reverse("signup"), language)

    def test_csrf_not_bypassed(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            reverse("google_login"), {}, secure=True,
            HTTP_REFERER="https://testserver/accounts/login/",
        )
        self.assertEqual(response.status_code, 403)

    def test_direct_get_still_requires_confirmation(self):
        response = self.client.get(
            reverse("google_login"), secure=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "socialaccount/login.html")


from django.test import SimpleTestCase


@override_settings(ALLOWED_HOSTS=["testserver"])
class SplashPolicyLinksTests(SimpleTestCase):
    def test_public_policy_links_en_es_pt(self):
        for lang, privacy, terms in (
            ("en", "Privacy Policy", "Terms of Service"),
            ("es", "Política de privacidad", "Términos de servicio"),
            ("pt", "Política de privacidade", "Termos de serviço"),
        ):
            with self.subTest(language=lang):
                response = self.client.get(
                    "/", {"lang": lang}, secure=True
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'class="legal-footer"')
                self.assertContains(
                    response,
                    f'<a href="/PrivacyPolicy/?lang={lang}">{privacy}</a>',
                    html=True,
                )
                self.assertContains(
                    response,
                    f'<a href="/TOS/?lang={lang}">{terms}</a>',
                    html=True,
                )
                for target in (
                    "/auctions/feed/",
                    "/auctions/signup/",
                    "/accounts/login/",
                ):
                    self.assertContains(response, f'href="{target}"')
