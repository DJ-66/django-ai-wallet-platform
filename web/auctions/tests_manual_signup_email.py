from html.parser import HTMLParser
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import urlsplit

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TransactionTestCase, override_settings
from django.urls import Resolver404, resolve, reverse

from auctions.models import BidWallet, NodeProfile, WalletTransaction


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="no-reply@example.test",
    ALLOWED_HOSTS=["signup.example.test", "testserver"],
)
class ManualEmailSignupTests(TransactionTestCase):

    def setUp(self):
        if (
            apps.is_installed("django.contrib.sites")
            and getattr(settings, "SITE_ID", None)
        ):
            from django.contrib.sites.models import Site

            Site.objects.update_or_create(
                pk=settings.SITE_ID,
                defaults={
                    "domain": "signup.example.test",
                    "name": "FANZ isolated test",
                },
            )
            Site.objects.clear_cache()

        mail.get_connection()
        mail.outbox.clear()

    def signup(self, username, language="en", referral=None):
        client = Client(raise_request_exception=False)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language

        url = reverse("signup") + f"?lang={language}"

        if referral:
            url += f"&ref={referral}"

        response = client.post(
            url,
            {
                "username": username,
                "email": f"{username}@example.test",
                "password": "test-password-123",
                "password_confirm": "test-password-123",
            },
            secure=True,
            HTTP_HOST="signup.example.test",
            HTTP_ACCEPT_LANGUAGE=language,
        )

        return client, response

    def activation_link(self, username):
        recipient = f"{username}@example.test"
        matched_messages = []

        for message in mail.outbox:
            if recipient not in message.to:
                continue

            links = set()

            for alternative in message.alternatives:
                content, mime = alternative[0], alternative[1]

                if mime != "text/html":
                    continue

                parser = LinkParser()
                parser.feed(str(content))

                for href in parser.links:
                    parsed = urlsplit(href)

                    try:
                        route = resolve(parsed.path)
                    except Resolver404:
                        continue

                    if route.url_name == "activate":
                        links.add(href)

            if links:
                matched_messages.append(links)

        self.assertEqual(
            len(matched_messages),
            1,
            "Expected exactly one activation email",
        )

        self.assertEqual(len(matched_messages[0]), 1)

        link = urlsplit(next(iter(matched_messages[0])))

        self.assertEqual(link.scheme, "https")
        self.assertEqual(link.netloc, "signup.example.test")

        return link.path + (
            f"?{link.query}" if link.query else ""
        )

    def assert_unrewarded(self, username):
        user = get_user_model().objects.filter(
            username=username,
        ).first()

        if user is None:
            return

        self.assertFalse(user.is_active)

        wallet = BidWallet.objects.filter(user=user).first()

        if wallet is not None:
            self.assertEqual(wallet.credits, 0)
            self.assertFalse(wallet.signup_bonus_given)
            self.assertFalse(wallet.referral_bonus_given)
            self.assertFalse(
                WalletTransaction.objects.filter(
                    receiver=wallet,
                ).exists()
            )

    def qualify_signup(self, username, language, parent=None):
        client, response = self.signup(
            username,
            language,
            parent.referral_code if parent else None,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "signup_check_email.html")
        self.assertContains(
            response, 'class="auth-card activation-card"'
        )

        user = get_user_model().objects.get(username=username)
        wallet = BidWallet.objects.get(user=user)

        self.assert_unrewarded(username)

        if parent:
            self.assertEqual(
                wallet.referred_by_id,
                parent.user_id,
            )
            parent.refresh_from_db()
            self.assertEqual(parent.credits, 0)

        link = self.activation_link(username)

        response = client.get(
            link,
            secure=True,
            HTTP_HOST="signup.example.test",
        )

        self.assertEqual(response.status_code, 302)

        user.refresh_from_db()
        wallet.refresh_from_db()

        self.assertTrue(user.is_active)
        self.assertTrue(wallet.signup_bonus_given)
        self.assertEqual(wallet.credits, 50)
        self.assertEqual(
            client.session["_auth_user_id"],
            str(user.pk),
        )

        self.assertEqual(
            WalletTransaction.objects.filter(
                receiver=wallet,
                sender__isnull=True,
                transaction_type="bonus",
                amount=50,
            ).count(),
            1,
        )

        if parent:
            parent.refresh_from_db()
            self.assertEqual(parent.credits, 50)
            self.assertTrue(wallet.referral_bonus_given)

            self.assertEqual(
                WalletTransaction.objects.filter(
                    receiver=parent,
                    sender__isnull=True,
                    transaction_type="commission",
                    amount=50,
                ).count(),
                1,
            )

        before = WalletTransaction.objects.count()

        replay = Client()

        response = replay.get(
            link,
            secure=True,
            HTTP_HOST="signup.example.test",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "activation_invalid.html")
        self.assertContains(
            response, 'class="auth-card activation-card"'
        )
        self.assertNotIn("_auth_user_id", replay.session)

        wallet.refresh_from_db()
        self.assertEqual(wallet.credits, 50)

        if parent:
            parent.refresh_from_db()
            self.assertEqual(parent.credits, 50)

        self.assertEqual(
            WalletTransaction.objects.count(),
            before,
        )

    def test_manual_signup_english(self):
        self.qualify_signup("mailtesten", "en")

    def test_manual_signup_spanish(self):
        self.qualify_signup("mailtestes", "es")

    def test_manual_signup_portuguese(self):
        self.qualify_signup("mailtestpt", "pt")

    def test_manual_signup_direct_referral(self):
        user = get_user_model().objects.create_user(
            username="mailreferrer",
        )

        parent, _ = BidWallet.objects.get_or_create(user=user)
        parent.referral_code = "MAILREF001"
        parent.credits = 0
        parent.save()

        self.qualify_signup("mailtestref", "en", parent)

    def registration_counts(self):
        return (
            get_user_model().objects.count(),
            NodeProfile.objects.count(),
            BidWallet.objects.count(),
            WalletTransaction.objects.count(),
        )

    def assert_retryable_failure(self, response, username, before):
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "account/signup.html")
        self.assertTemplateNotUsed(
            response,
            "signup_check_email.html",
        )
        self.assertContains(
            response,
            "We could not send your activation email.",
        )
        self.assertFalse(
            get_user_model().objects.filter(
                username=username,
            ).exists()
        )
        self.assertEqual(self.registration_counts(), before)

    def test_zero_send_does_not_claim_email_sent(self):
        before = self.registration_counts()

        with patch(
            "auctions.views.EmailMultiAlternatives.send",
            return_value=0,
        ) as sender:
            _, response = self.signup("mailtestzero")

        sender.assert_called_once()

        self.assert_retryable_failure(
            response,
            "mailtestzero",
            before,
        )

        self.qualify_signup("mailtestzero", "en")

    def test_smtp_failure_has_controlled_response(self):
        before = self.registration_counts()

        with patch(
            "auctions.views.EmailMultiAlternatives.send",
            side_effect=SMTPException("Synthetic SMTP failure"),
        ) as sender:
            _, response = self.signup("mailtestsmtp")

        sender.assert_called_once()

        self.assert_retryable_failure(
            response,
            "mailtestsmtp",
            before,
        )

        self.qualify_signup("mailtestsmtp", "en")

    def test_failed_referral_signup_preserves_retry_session(self):
        user = get_user_model().objects.create_user(
            username="retryreferrer",
        )

        parent, _ = BidWallet.objects.get_or_create(user=user)
        parent.referral_code = "RETRYREF01"
        parent.credits = 0
        parent.save()

        before = self.registration_counts()

        with patch(
            "auctions.views.EmailMultiAlternatives.send",
            return_value=0,
        ):
            client, response = self.signup(
                "mailretryref",
                "en",
                parent.referral_code,
            )

        self.assert_retryable_failure(
            response,
            "mailretryref",
            before,
        )

        self.assertEqual(
            client.session["referral_code"],
            parent.referral_code,
        )

        response = client.post(
            reverse("signup"),
            {
                "username": "mailretryref",
                "email": "mailretryref@example.test",
                "password": "test-password-123",
                "password_confirm": "test-password-123",
            },
            secure=True,
            HTTP_HOST="signup.example.test",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "signup_check_email.html",
        )

        customer = get_user_model().objects.get(
            username="mailretryref",
        )

        wallet = BidWallet.objects.get(user=customer)

        self.assertEqual(wallet.referred_by_id, parent.user_id)
        self.assert_unrewarded("mailretryref")

        parent.refresh_from_db()
        self.assertEqual(parent.credits, 0)

        response = client.get(
            self.activation_link("mailretryref"),
            secure=True,
            HTTP_HOST="signup.example.test",
        )

        self.assertEqual(response.status_code, 302)

        parent.refresh_from_db()
        wallet.refresh_from_db()

        self.assertEqual(parent.credits, 50)
        self.assertEqual(wallet.credits, 50)
        self.assertTrue(wallet.signup_bonus_given)
        self.assertTrue(wallet.referral_bonus_given)

    def test_localized_email_failure_messages(self):
        translations = {
            "es": (
                "No pudimos enviar tu correo de activación. "
                "Inténtalo de nuevo."
            ),
            "pt": (
                "Não foi possível enviar seu e-mail de ativação. "
                "Tente novamente."
            ),
        }

        for language, expected in translations.items():
            with self.subTest(language=language):
                username = f"mailretry{language}"
                before = self.registration_counts()

                client = Client(raise_request_exception=False)
                client.cookies[settings.LANGUAGE_COOKIE_NAME] = language

                with patch(
                    "auctions.views.EmailMultiAlternatives.send",
                    return_value=0,
                ):
                    response = client.post(
                        reverse("signup") + f"?lang={language}",
                        {
                            "username": username,
                            "email": f"{username}@example.test",
                            "password": "test-password-123",
                            "password_confirm": "test-password-123",
                        },
                        secure=True,
                        HTTP_HOST="signup.example.test",
                        HTTP_ACCEPT_LANGUAGE=language,
                    )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected)
                self.assertTemplateNotUsed(
                    response,
                    "signup_check_email.html",
                )
                self.assertFalse(
                    get_user_model().objects.filter(
                        username=username,
                    ).exists()
                )
                self.assertEqual(
                    self.registration_counts(),
                    before,
                )
