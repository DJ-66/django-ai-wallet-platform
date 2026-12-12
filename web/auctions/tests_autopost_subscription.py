from django.contrib.auth import get_user_model
from django.test import TestCase, Client, override_settings
from django.urls import reverse

from auctions.models import (
    AutoPostEntitlement,
    BidWallet,
    WalletTransaction,
)


@override_settings(AUTOPOST_COMMERCIAL_ENABLED=True)
class AutoPostSubscriptionTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="autopost_customer"
        )
        self.wallet = BidWallet.objects.create(
            user=self.user,
            credits=500,
        )
        self.url = reverse("autopost_subscription")

    def token(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.context["purchase_token"]

    def assert_balance(self, expected):
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, expected)

    def test_guest_requires_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assert_balance(500)

    def test_get_does_not_charge(self):
        self.client.force_login(self.user)
        self.token()
        self.assert_balance(500)
        self.assertFalse(AutoPostEntitlement.objects.exists())

    def test_confirmed_purchase(self):
        self.client.force_login(self.user)
        response = self.client.post(self.url, {
            "purchase_token": self.token(),
            "confirm": "yes",
        })
        self.assertRedirects(response, self.url)
        self.assert_balance(350)
        self.assertEqual(
            AutoPostEntitlement.objects.filter(
                account=self.user
            ).count(), 1
        )

    def test_duplicate_confirmation_charges_once(self):
        self.client.force_login(self.user)
        data = {
            "purchase_token": self.token(),
            "confirm": "yes",
        }
        self.client.post(self.url, data)
        self.client.post(self.url, data)

        self.assert_balance(350)
        self.assertEqual(
            WalletTransaction.objects.filter(
                transaction_type="autopost_subscription"
            ).count(), 1
        )

    def test_confirmation_required(self):
        self.client.force_login(self.user)
        self.client.post(self.url, {
            "purchase_token": self.token(),
        })
        self.assert_balance(500)

    def test_invalid_confirmation_rejected(self):
        self.client.force_login(self.user)
        self.client.post(self.url, {
            "purchase_token": "invalid",
            "confirm": "yes",
        })
        self.assert_balance(500)

    def test_insufficient_credits(self):
        self.wallet.credits = 149
        self.wallet.save(update_fields=["credits"])
        self.client.force_login(self.user)
        self.client.post(self.url, {
            "purchase_token": self.token(),
            "confirm": "yes",
        })
        self.assert_balance(149)
        self.assertFalse(AutoPostEntitlement.objects.exists())

    def test_csrf_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.url, {
            "confirm": "yes",
        })
        self.assertEqual(response.status_code, 403)
        self.assert_balance(500)

    @override_settings(AUTOPOST_COMMERCIAL_ENABLED=False)
    def test_commercial_activation_disabled(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self.client.get(self.url).status_code, 403
        )
        self.assertEqual(
            self.client.post(self.url, {
                "confirm": "yes",
            }).status_code, 403
        )

        self.assert_balance(500)
        self.assertFalse(AutoPostEntitlement.objects.exists())
