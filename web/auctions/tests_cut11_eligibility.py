"""CUT-11 eligibility applies to the owner and never spends credits."""

from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from businesses.models import BusinessListing
from .capabilities import can_create_events, meets_payment_qr_minimum
from .models import BidWallet, Event


class EventEligibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="Cut11Owner")
        cls.wallet, _ = BidWallet.objects.get_or_create(user=cls.owner)
        cls.business = BusinessListing.objects.create(
            name="Example Venue", slug="example-venue", industry="services",
            owner=cls.owner, is_active=True,
        )

    def setUp(self):
        self.client.force_login(self.owner)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.create = reverse("create_event")
        self.payload = {
            "event_type": "general",
            "title": "Open Studio",
            "description": "A public exhibition",
            "start_at": (timezone.localtime() + timedelta(days=7)).strftime(
                "%Y-%m-%dT18:00"
            ),
        }

    def balance(self, amount):
        self.wallet.credits = amount
        self.wallet.save(update_fields=["credits"])

    def test_missing_wallet_and_anonymous(self):
        self.assertFalse(can_create_events(AnonymousUser()))
        self.assertFalse(can_create_events(SimpleNamespace(is_authenticated=True)))
        self.assertFalse(meets_payment_qr_minimum(None))

    def test_event_and_business_links_match_create_access(self):
        for amount in (99, 100, 101, 199, 200, 300, 1000):
            with self.subTest(amount=amount):
                self.balance(amount)
                for route in ("event_list", "businesses:my_businesses"):
                    response = self.client.get(reverse(route))
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(self.create in response.content.decode(), amount >= 100)
                response = self.client.get(self.create)
                self.assertEqual(response.status_code, 200 if amount >= 100 else 302)

    def test_direct_post_below_minimum_rejected_in_all_languages(self):
        self.balance(99)
        for code, words in (
            ("en", "100 FANZ credits"), ("es", "100 créditos FANZ"),
            ("pt", "100 créditos FANZ"),
        ):
            with self.subTest(code=code):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
                response = self.client.post(self.create, self.payload)
                self.assertRedirects(response, reverse("wallet"), fetch_redirect_response=False)
                messages = list(get_messages(response.wsgi_request))
                self.assertIn(words, str(messages[-1]))
        self.assertFalse(Event.objects.filter(creator=self.owner).exists())

    def test_exactly_100_creates_event_and_preserves_balance(self):
        self.balance(100)
        response = self.client.post(self.create, self.payload)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Event.objects.filter(creator=self.owner, title="Open Studio").exists())
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 100)
