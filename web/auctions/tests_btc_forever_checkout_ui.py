"""Customer checkout integration with synthetic providers only."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .btc_forever_contract import (
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
)
from .btcpay import BTCPayError
from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    BTCForeverPaymentClaim,
    PaymentIntent,
    UserProfile,
    VendingProduct,
)


ORIGIN = "https://pay.example.invalid"
RECIPIENT = "0x" + "a" * 64


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED=True,
    BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=ORIGIN,
    BTC_FOREVER_SUI_RECIPIENT_ADDRESS=RECIPIENT,
    BTC_FOREVER_WALL_ENABLED=False,
)
class BTCForeverCheckoutUITests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="checkoutcustomer"
        )

        seller = User.objects.create_user(
            username="checkoutplatform"
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=seller
        )

        profile.is_platform_account = True
        profile.save()

        VendingProduct.objects.create(
            seller=seller,
            product_key=PRODUCT_KEY,
            display_name="Synthetic Bitcoin Forever",
            price_usd=PRICE_USD,
            fulfillment_type=SERVICE_KEY,
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
        )

        official = User.objects.create_user(
            username="btc"
        )

        official_profile, _ = UserProfile.objects.get_or_create(
            user=official
        )

        official_profile.is_platform_account = True
        official_profile.save()

        self.client.force_login(self.buyer)

        self.message = "The world forgets. Bitcoin remembers."

        self.preview_url = (
            reverse("btc_forever_preview") + "?lang=en"
        )

        self.checkout_url = (
            reverse("btc_forever_checkout") + "?lang=en"
        )

        invoice_patch = patch(
            "auctions.btcpay.create_invoice"
        )

        quote_patch = patch(
            "auctions.sui_quote_services.quote_sui_payment"
        )

        self.invoice = invoice_patch.start()
        self.quote = quote_patch.start()

        self.addCleanup(invoice_patch.stop)
        self.addCleanup(quote_patch.stop)

        self.invoice.return_value = {
            "id": "synthetic-ui-invoice",
            "checkoutLink": ORIGIN + "/checkout/ui",
        }

        now = timezone.now()

        self.quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address": RECIPIENT,
                "amount_mist": "1000000000",
                "amount_sui": "1",
                "sui_usd_price": "7",
                "quoted_at": now.isoformat(),
                "quote_expires_at": (
                    now + timedelta(minutes=15)
                ).isoformat(),
            }
        }

    def preview(self):
        response = self.client.post(
            self.preview_url,
            {"message": self.message, "consent": "yes"},
        )

        self.assertEqual(response.status_code, 200)

        return response

    def token(self):
        token = self.preview().context["btc_review_token"]
        self.assertTrue(token)
        return token

    def checkout(self, token, method="btc", **overrides):
        data = {
            "review_token": token,
            "message": self.message,
            "consent": "yes",
            "payment_method": method,
        }

        data.update(overrides)

        return self.client.post(
            self.checkout_url,
            data,
        )

    def assert_no_payment(self):
        self.assertEqual(PaymentIntent.objects.count(), 0)
        self.invoice.assert_not_called()
        self.quote.assert_not_called()

    def tearDown(self):
        self.assertEqual(
            BTCForeverPublication.objects.count(), 0
        )

        self.assertEqual(
            BTCForeverPaymentClaim.objects.count(), 0
        )

        self.assertFalse(
            PaymentIntent.objects.filter(
                paid_at__isnull=False
            ).exists()
        )

    def test_initial_page_has_no_enabled_payment_buttons(self):
        response = self.client.get(
            reverse("btc_forever") + "?lang=en"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-btc-direct-pay")
        self.assert_no_payment()

    def test_preview_enables_three_direct_buttons(self):
        response = self.preview()

        self.assertContains(
            response, "name=\"payment_method\"", count=3
        )

        self.assertNotContains(response, 'id="btc-review-form"')
        self.assertContains(response, self.message)

        self.assertEqual(BTCForeverOrder.objects.count(), 0)
        self.assert_no_payment()

    def test_btc_direct_checkout(self):
        response = self.checkout(self.token(), "btc")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"], ORIGIN + "/checkout/ui"
        )

        order = BTCForeverOrder.objects.get()

        self.assertEqual(order.message, self.message)
        self.assertEqual(order.payment_method, "btc")
        self.assertEqual(order.status, "awaiting_payment")
        self.assertIsNone(order.reviewer_id)

        self.invoice.assert_called_once()

    def test_doge_direct_checkout(self):
        response = self.checkout(self.token(), "doge")

        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            self.invoice.call_args.kwargs[
                "checkout"
            ]["paymentMethods"],
            ["DOGE-CHAIN"],
        )

        self.invoice.assert_called_once()

    def test_sui_quote_owner_status(self):
        response = self.checkout(self.token(), "sui")

        self.assertEqual(response.status_code, 302)

        order = BTCForeverOrder.objects.get()

        self.assertTrue(
            response["Location"].startswith(
                reverse(
                    "btc_forever_order",
                    kwargs={"order_id": order.pk},
                )
            )
        )

        status = self.client.get(response["Location"])

        self.assertEqual(status.status_code, 200)

        self.assertContains(status, "SUI quote prepared.")
        self.assertContains(status, "1 SUI")
        self.assertNotContains(status, RECIPIENT)

        self.quote.assert_called_once()
        self.invoice.assert_not_called()

    def test_stale_message_rejected(self):
        response = self.checkout(
            self.token(),
            message="Changed after preview",
        )

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_consent_revocation_rejected(self):
        response = self.checkout(
            self.token(),
            consent="",
        )

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_foreign_token_rejected(self):
        token = self.token()

        other = get_user_model().objects.create_user(
            username="foreigncheckoutcustomer"
        )

        self.client.force_login(other)

        response = self.checkout(token)

        self.assertEqual(response.status_code, 403)
        self.assert_no_payment()

    def test_anonymous_checkout_rejected(self):
        token = self.token()

        self.client.logout()

        response = self.checkout(token)

        self.assertEqual(response.status_code, 403)
        self.assert_no_payment()

    def test_tampered_token_rejected(self):
        response = self.checkout(self.token() + "tampered")

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_expired_token_rejected(self):
        token = self.token()

        with patch(
            "auctions.btc_forever_views.REVIEW_TOKEN_MAX_AGE",
            -1,
        ):
            response = self.checkout(token)

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_duplicate_fields_rejected(self):
        response = self.checkout(
            self.token(),
            payment_method=["btc", "doge"],
        )

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_invalid_payment_method_rejected(self):
        response = self.checkout(self.token(), "credits")

        self.assertEqual(response.status_code, 400)
        self.assert_no_payment()

    def test_repeat_checkout_reuses_invoice(self):
        token = self.token()

        first = self.checkout(token)
        second = self.checkout(token)

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(first["Location"], second["Location"])

        self.assertEqual(PaymentIntent.objects.count(), 1)
        self.invoice.assert_called_once()

    def test_provider_failure_preserves_private_order(self):
        token = self.token()

        self.invoice.side_effect = BTCPayError(
            "Synthetic interrupted response"
        )

        first = self.checkout(token)
        second = self.checkout(token)

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)

        self.invoice.assert_called_once()

        response = self.client.get(first["Location"])

        self.assertEqual(response.status_code, 200)

        self.assertContains(
            response,
            "Checkout unavailable. Please do not send payment.",
        )

    def test_each_checkout_gate_fails_closed(self):
        token = self.token()

        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
            "BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    response = self.checkout(token)
                    self.assertEqual(response.status_code, 404)

        self.assert_no_payment()

    def test_legacy_review_route_disabled_in_direct_mode(self):
        response = self.client.post(
            reverse("btc_forever_review"),
            {"review_token": self.token()},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(BTCForeverOrder.objects.count(), 0)
        self.assert_no_payment()

    def test_checkout_requires_csrf(self):
        token = self.token()

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)

        response = client.post(
            self.checkout_url,
            {
                "review_token": token,
                "message": self.message,
                "consent": "yes",
                "payment_method": "btc",
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assert_no_payment()
