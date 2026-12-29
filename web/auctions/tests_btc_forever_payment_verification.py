"""No real provider requests or blockchain transactions."""

from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from .btc_forever_contract import (
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
    order_binding,
    payment_binding,
)
from .btc_forever_services import BTCForeverError
from .btc_forever_payment_verification import (
    reconcile_btcpay_provider,
    verify_provider_report,
)
from .models import (
    BTCForeverOrder,
    PaymentIntent,
    VendingProduct,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_PUBLICATION_ENABLED=False,
    BTCPAY_STORE_ID="synthetic-store",
)
class BTCForeverProviderTests(TestCase):

    def fixture(self, method="btc"):
        User = get_user_model()

        buyer = User.objects.create_user(
            username=f"buyer-{uuid4()}"
        )

        reviewer = User.objects.create_user(
            username=f"reviewer-{uuid4()}",
            is_superuser=True,
        )

        product, _ = VendingProduct.objects.get_or_create(
            product_key=PRODUCT_KEY,
            defaults={
                "seller": reviewer,
                "display_name": "BTC Forever fixture",
                "price_usd": PRICE_USD,
                "fulfillment_type": SERVICE_KEY,
                "mode": "pay",
                "settlement_mode": "platform",
            },
        )

        key = uuid4()
        now = timezone.now()
        message = "Forever fixture. Fanz.to/BTC"

        binding = order_binding(key, buyer.pk, message)
        rail_binding = payment_binding(
            key, buyer.pk, message, method
        )

        intent = PaymentIntent.objects.create(
            user=buyer,
            vending_product=product,
            purpose="platform_service",
            status="settled",
            amount=PRICE_USD,
            currency="USD",
            settlement_source="btcpay",
            btcpay_invoice_id=f"fixture-{key}",
            paid_at=now,
            metadata={
                "service": SERVICE_KEY,
                "payment_method": method,
                "btc_forever_order_id": str(key),
                "binding_sha256": binding,
                "payment_binding_sha256": rail_binding,
            },
        )

        order = BTCForeverOrder.objects.create(
            id=key,
            buyer=buyer,
            reviewer=reviewer,
            message=message,
            binding_sha256=binding,
            approved_binding_sha256=binding,
            payment_binding_sha256=rail_binding,
            payment_method=method,
            payment_intent=intent,
            price_usd=PRICE_USD,
            consented_at=now,
            reviewed_at=now,
            status="payment_review",
        )

        invoice = {
            "id": intent.btcpay_invoice_id,
            "storeId": "synthetic-store",
            "status": "Settled",
            "additionalStatus": "None",
            "currency": "USD",
            "amount": "7.00",
            "metadata": {
                "payment_intent_id": intent.pk,
                "purpose": intent.purpose,
                "source": "FANZ",
                "payment_method": method,
            },
        }

        methods = [{
            "paymentMethodId":
                method.upper() + "-CHAIN",
            "currency": method.upper(),
            "amount": "0.0001",
            "paymentMethodPaid": "0.0001",
            "due": "0",
            "payments": [{
                "id": f"synthetic-payment-{key}",
                "status": "Settled",
                "value": "0.0001",
            }],
        }]

        return order, invoice, methods

    def test_btc_provider_report(self):
        order, invoice, methods = self.fixture()

        report = verify_provider_report(
            order, invoice, methods
        )

        self.assertTrue(report["provider_verified"])
        self.assertFalse(report["chain_verified"])
        self.assertFalse(report["publication_authorized"])

    def test_doge_provider_report(self):
        order, invoice, methods = self.fixture("doge")

        report = verify_provider_report(
            order, invoice, methods
        )

        self.assertEqual(report["rail"], "DOGE-CHAIN")

    def test_invoice_exceptions_rejected(self):
        order, invoice, methods = self.fixture()

        for status in (
            "Marked", "PaidPartial", "PaidLate",
            "PaidOver", "Invalid", None,
        ):
            with self.subTest(status=status):
                bad = dict(
                    invoice, additionalStatus=status
                )

                with self.assertRaises(BTCForeverError):
                    verify_provider_report(
                        order, bad, methods
                    )

    def test_wrong_invoice_binding_rejected(self):
        order, invoice, methods = self.fixture()

        for key, value in (
            ("id", "wrong"),
            ("storeId", "wrong"),
            ("currency", "EUR"),
            ("amount", "6.99"),
            ("status", "Processing"),
        ):
            with self.subTest(key=key):
                with self.assertRaises(BTCForeverError):
                    verify_provider_report(
                        order,
                        dict(invoice, **{key: value}),
                        methods,
                    )

        bad = deepcopy(invoice)
        bad["metadata"]["payment_intent_id"] = -1

        with self.assertRaises(BTCForeverError):
            verify_provider_report(order, bad, methods)

    def test_unsettled_or_wrong_rail_rejected(self):
        order, invoice, methods = self.fixture()

        bad = deepcopy(methods)
        bad[0]["payments"][0]["status"] = "Processing"

        with self.assertRaises(BTCForeverError):
            verify_provider_report(order, invoice, bad)

        bad = deepcopy(methods)
        bad[0]["paymentMethodId"] = "DOGE-CHAIN"

        with self.assertRaises(BTCForeverError):
            verify_provider_report(order, invoice, bad)

    def test_invalid_payment_amounts_rejected(self):
        order, invoice, methods = self.fixture()

        for value in ("0", "NaN", "-1", "Infinity"):
            with self.subTest(value=value):
                bad = deepcopy(methods)
                bad[0]["payments"][0]["value"] = value

                with self.assertRaises(BTCForeverError):
                    verify_provider_report(
                        order, invoice, bad
                    )

        bad = deepcopy(methods)
        bad[0]["due"] = "0.00001"

        with self.assertRaises(BTCForeverError):
            verify_provider_report(order, invoice, bad)

    def test_duplicate_payment_identity_rejected(self):
        order, invoice, methods = self.fixture()

        methods[0]["payments"].append(
            deepcopy(methods[0]["payments"][0])
        )

        with self.assertRaises(BTCForeverError):
            verify_provider_report(
                order, invoice, methods
            )

    def test_reconciliation_is_read_only(self):
        order, invoice, methods = self.fixture()

        module = (
            "auctions.btc_forever_payment_verification"
        )

        with patch(
            module + ".get_invoice",
            return_value=invoice,
        ) as get_invoice, patch(
            module + ".get_invoice_payment_methods",
            return_value=methods,
        ) as get_methods:
            first = reconcile_btcpay_provider(
                order_id=order.pk
            )

            second = reconcile_btcpay_provider(
                order_id=order.pk
            )

        self.assertEqual(first, second)
        self.assertEqual(get_invoice.call_count, 2)
        self.assertEqual(get_methods.call_count, 2)

        order.refresh_from_db()

        self.assertEqual(order.status, "payment_review")
        self.assertIsNone(order.paid_at)
        self.assertFalse(
            first["publication_authorized"]
        )

    @override_settings(
        BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED=False
    )
    def test_disabled_means_no_provider_calls(self):
        order, _, _ = self.fixture()

        with patch(
            "auctions.btc_forever_payment_verification."
            "get_invoice"
        ) as provider:

            with self.assertRaises(BTCForeverError):
                reconcile_btcpay_provider(
                    order_id=order.pk
                )

            provider.assert_not_called()
