from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .btc_forever_services import review_order
from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    PaymentIntent,
    UserProfile,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_WALL_ENABLED=False,
)
class BTCForeverReviewUITests(TestCase):

    def setUp(self):
        User = get_user_model()

        official = User.objects.create_user(username="btc")
        profile, _ = UserProfile.objects.get_or_create(user=official)
        profile.is_platform_account = True
        profile.display_name = "BTC Forever"
        profile.save()

        self.buyer = User.objects.create_user(username="reviewbuyer")
        self.other = User.objects.create_user(username="reviewother")

        self.operator = User.objects.create_user(
            username="reviewoperator",
            is_staff=True,
            is_superuser=True,
        )

        self.client.force_login(self.buyer)

        self.preview = reverse("btc_forever_preview")
        self.submit = reverse("btc_forever_review")
        self.message = "Bitcoin remembers. Paraguay, 2026."

    def financial_counts(self):
        return (
            PaymentIntent.objects.count(),
            BTCForeverPublication.objects.count(),
        )

    def token(self):
        response = self.client.post(
            self.preview + "?lang=en",
            {"message": self.message, "consent": "yes"},
        )
        self.assertEqual(response.status_code, 200)
        token = response.context["btc_review_token"]
        self.assertTrue(token)
        return token

    def submit_token(self, token):
        return self.client.post(
            self.submit + "?lang=en",
            {"review_token": token},
        )

    def test_preview_has_no_order_or_financial_side_effects(self):
        before = self.financial_counts()
        self.token()

        self.assertEqual(BTCForeverOrder.objects.count(), 0)
        self.assertEqual(self.financial_counts(), before)

    def test_exact_message_submission_is_idempotent(self):
        before = self.financial_counts()
        token = self.token()

        for _ in range(2):
            response = self.submit_token(token)
            self.assertEqual(response.status_code, 302)

        order = BTCForeverOrder.objects.get()

        self.assertEqual(order.buyer, self.buyer)
        self.assertEqual(order.message, self.message)
        self.assertEqual(order.status, "review")
        self.assertIsNone(order.payment_intent_id)
        self.assertEqual(self.financial_counts(), before)

    def test_disabled_checkout_or_publication_blocks_submission(self):
        token = self.token()

        for gate in (
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_ENABLED",
        ):
            with self.subTest(gate=gate):
                with self.settings(**{gate: False}):
                    response = self.submit_token(token)
                    self.assertEqual(response.status_code, 404)

        self.assertFalse(BTCForeverOrder.objects.exists())

    def test_anonymous_buyer_cannot_submit(self):
        token = self.token()
        self.client.logout()

        response = self.submit_token(token)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(BTCForeverOrder.objects.exists())

    def test_tampered_preview_is_rejected(self):
        token = self.token()

        response = self.submit_token(token + "tampered")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(BTCForeverOrder.objects.exists())

    def test_expired_preview_is_rejected(self):
        with patch("django.core.signing.time.time", return_value=1):
            token = self.token()

        response = self.submit_token(token)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(BTCForeverOrder.objects.exists())

    def test_foreign_token_and_order_status_rejected(self):
        token = self.token()

        response = self.submit_token(token)
        self.assertEqual(response.status_code, 302)

        order = BTCForeverOrder.objects.get()

        self.client.force_login(self.other)

        response = self.submit_token(token)
        self.assertEqual(response.status_code, 403)

        response = self.client.get(
            reverse("btc_forever_order", kwargs={"order_id": order.pk})
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(BTCForeverOrder.objects.count(), 1)

    def test_review_submission_requires_csrf(self):
        token = self.token()

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)

        response = client.post(
            self.submit,
            {"review_token": token},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(BTCForeverOrder.objects.exists())

    def test_owner_status_reflects_approval_without_payment(self):
        before = self.financial_counts()

        response = self.submit_token(self.token())
        self.assertEqual(response.status_code, 302)

        order = BTCForeverOrder.objects.get()

        url = reverse(
            "btc_forever_order",
            kwargs={"order_id": order.pk},
        ) + "?lang=en"

        response = self.client.get(url)
        self.assertContains(response, "Awaiting content approval")

        review_order(
            order_id=order.pk,
            reviewer=self.operator,
            expected_binding=order.binding_sha256,
            approve=True,
        )

        response = self.client.get(url)

        self.assertContains(response, "Message approved.")
        self.assertContains(response, "Payment is not yet available")
        self.assertEqual(self.financial_counts(), before)

    def test_duplicate_token_fields_and_get_rejected(self):
        token = self.token()

        response = self.client.post(
            self.submit,
            {"review_token": [token, token]},
        )

        self.assertEqual(response.status_code, 400)

        response = self.client.get(self.submit)
        self.assertEqual(response.status_code, 405)

        self.assertFalse(BTCForeverOrder.objects.exists())
