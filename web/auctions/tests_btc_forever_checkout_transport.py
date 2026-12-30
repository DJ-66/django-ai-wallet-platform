"""Synthetic provider tests: no real calls, payments, or publication."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .btc_forever_checkout_transport import (
    ATTEMPT_KEY,
    prepare_provider_checkout,
)
from .btc_forever_contract import (
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
    order_binding,
)
from .btc_forever_services import (
    BTCForeverError,
    prepare_customer_checkout,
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


RECIPIENT = "0x" + "a" * 64
ORIGIN = "https://pay.example.invalid"


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=ORIGIN,
    BTC_FOREVER_SUI_RECIPIENT_ADDRESS=RECIPIENT,
)
class BTCForeverCheckoutTransportTests(TransactionTestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="providerbuyer"
        )

        self.seller = User.objects.create_user(
            username="providerplatform"
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=self.seller
        )

        profile.is_platform_account = True
        profile.save()

        self.product = VendingProduct.objects.create(
            seller=self.seller,
            product_key=PRODUCT_KEY,
            display_name="Synthetic Forever product",
            price_usd=PRICE_USD,
            fulfillment_type=SERVICE_KEY,
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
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
            "id": "synthetic-invoice",
            "checkoutLink": ORIGIN + "/checkout/synthetic",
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

    def local_order(self, method="btc"):
        key = uuid4()
        message = "The world forgets. Bitcoin remembers."

        prepare_customer_checkout(
            buyer=self.buyer,
            request_id=key,
            message=message,
            consent=True,
            expected_binding=order_binding(
                key, self.buyer.pk, message
            ),
            method=method,
        )

        return BTCForeverOrder.objects.get(pk=key)

    def prepare(self, order, buyer=None):
        return prepare_provider_checkout(
            buyer=buyer or self.buyer,
            order_id=order.pk,
        )

    def marker(self, order):
        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        return intent.metadata.get(ATTEMPT_KEY)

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

    def test_btc_invoice(self):
        order = self.local_order("btc")
        result = self.prepare(order)

        self.assertEqual(
            result["checkout_url"],
            ORIGIN + "/checkout/synthetic",
        )

        self.invoice.assert_called_once()
        self.quote.assert_not_called()

        kwargs = self.invoice.call_args.kwargs

        self.assertEqual(kwargs["amount"], PRICE_USD)
        self.assertEqual(kwargs["currency"], "USD")
        self.assertEqual(
            kwargs["checkout"]["paymentMethods"],
            ["BTC-CHAIN"],
        )

        self.assertEqual(
            self.marker(order)["state"], "completed"
        )

    def test_doge_invoice(self):
        order = self.local_order("doge")
        result = self.prepare(order)

        self.assertEqual(result["payment_method"], "doge")
        self.invoice.assert_called_once()
        self.quote.assert_not_called()

        self.assertEqual(
            self.invoice.call_args.kwargs[
                "checkout"
            ]["paymentMethods"],
            ["DOGE-CHAIN"],
        )

    def test_sui_frozen_quote(self):
        order = self.local_order("sui")
        result = self.prepare(order)

        self.invoice.assert_not_called()
        self.quote.assert_called_once_with(
            amount_usd=PRICE_USD
        )

        self.assertEqual(
            result["quote"]["recipient"], RECIPIENT
        )

        self.assertEqual(
            result["quote"]["amount_mist"],
            "1000000000",
        )

        self.assertEqual(
            self.marker(order)["state"], "completed"
        )

    def test_duplicate_invoice_request_reuses_checkout(self):
        order = self.local_order()

        first = self.prepare(order)
        second = self.prepare(order)

        self.assertEqual(first, second)
        self.invoice.assert_called_once()
        self.assertEqual(PaymentIntent.objects.count(), 1)

    def test_duplicate_sui_request_reuses_quote(self):
        order = self.local_order("sui")

        first = self.prepare(order)
        second = self.prepare(order)

        self.assertEqual(first, second)
        self.quote.assert_called_once()

    def test_interrupted_invoice_not_repeated(self):
        order = self.local_order()

        self.invoice.side_effect = BTCPayError(
            "Synthetic interrupted provider response"
        )

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.assertEqual(
            self.marker(order)["state"], "started"
        )

        self.invoice.side_effect = None

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.invoice.assert_called_once()

    def test_committed_attempt_recovers_saved_invoice(self):
        order = self.local_order()
        original = self.prepare(order)

        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        intent.metadata[ATTEMPT_KEY]["state"] = "started"
        intent.save(update_fields=["metadata"])

        recovered = self.prepare(order)

        self.assertEqual(original, recovered)
        self.invoice.assert_called_once()

        self.assertEqual(
            self.marker(order)["state"], "completed"
        )

    def test_foreign_order_rejected(self):
        order = self.local_order()

        other = get_user_model().objects.create_user(
            username="foreignproviderbuyer"
        )

        with self.assertRaises(BTCForeverError):
            self.prepare(order, buyer=other)

        self.invoice.assert_not_called()
        self.quote.assert_not_called()

    def test_each_gate_fails_closed(self):
        order = self.local_order()

        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    with self.assertRaises(BTCForeverError):
                        self.prepare(order)

        self.assertIsNone(self.marker(order))
        self.invoice.assert_not_called()

    def test_provider_gate_default_is_closed(self):
        order = self.local_order()

        with override_settings(
            BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=False
        ):
            with self.assertRaises(BTCForeverError):
                self.prepare(order)

        self.assertIsNone(self.marker(order))
        self.invoice.assert_not_called()

    def test_unconfigured_invoice_destination_rejected(self):
        order = self.local_order()

        with override_settings(
            BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=""
        ):
            with self.assertRaises(BTCForeverError):
                self.prepare(order)

        self.assertIsNone(self.marker(order))
        self.invoice.assert_not_called()

    def test_foreign_invoice_destination_rejected(self):
        order = self.local_order()

        self.invoice.return_value[
            "checkoutLink"
        ] = "https://foreign.example.invalid/pay"

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.invoice.assert_called_once()

    def test_insecure_invoice_destination_rejected(self):
        order = self.local_order()

        self.invoice.return_value[
            "checkoutLink"
        ] = "http://pay.example.invalid/checkout"

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.invoice.assert_called_once()

    def test_foreign_sui_recipient_rejected(self):
        order = self.local_order("sui")

        self.quote.return_value[
            "quote"
        ]["recipient_address"] = "0x" + "b" * 64

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.quote.assert_called_once()

    def test_expired_sui_quote_not_repriced(self):
        order = self.local_order("sui")
        self.prepare(order)

        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        now = timezone.now()

        intent.metadata["sui_quoted_at"] = (
            now - timedelta(minutes=30)
        ).isoformat()

        intent.metadata["sui_quote_expires_at"] = (
            now - timedelta(minutes=15)
        ).isoformat()

        intent.save(update_fields=["metadata"])

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.quote.assert_called_once()

    def test_tampered_attempt_binding_rejected(self):
        order = self.local_order()
        self.prepare(order)

        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        intent.metadata[ATTEMPT_KEY][
            "payment_binding_sha256"
        ] = "0" * 64

        intent.save(update_fields=["metadata"])

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.invoice.assert_called_once()

    def test_nested_transaction_rejected_before_provider(self):
        order = self.local_order()

        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                self.prepare(order)

        self.assertIsNone(self.marker(order))
        self.invoice.assert_not_called()

    def test_disabled_platform_product_rejected(self):
        order = self.local_order()

        self.product.is_active = False
        self.product.save(update_fields=["is_active"])

        with self.assertRaises(BTCForeverError):
            self.prepare(order)

        self.assertIsNone(self.marker(order))
        self.invoice.assert_not_called()
