"""Disposable local database tests. No provider or blockchain requests."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase, override_settings

from .btc_forever_contract import (
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
    order_binding,
)
from .btc_forever_services import (
    BTCForeverError,
    assert_approved,
    assert_payment_intent,
    create_review_order,
    prepare_customer_checkout,
    review_order,
)
from .btc_forever_authorization import assert_authorized
from .models import (
    BTCForeverOrder,
    BTCForeverPaymentClaim,
    BTCForeverPublication,
    PaymentIntent,
    UserProfile,
    VendingProduct,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
)
class BTCForeverDirectCheckoutTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="directbuyer"
        )

        self.seller = User.objects.create_user(
            username="directplatformseller"
        )

        self.profile, _ = UserProfile.objects.get_or_create(
            user=self.seller
        )

        self.profile.is_platform_account = True
        self.profile.save()

        self.product = VendingProduct.objects.create(
            seller=self.seller,
            product_key=PRODUCT_KEY,
            display_name="Bitcoin Forever",
            price_usd=PRICE_USD,
            fulfillment_type=SERVICE_KEY,
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
        )

        self.key = uuid4()
        self.message = "The world forgets. Bitcoin remembers."

    def checkout(self, **overrides):
        args = {
            "buyer": self.buyer,
            "request_id": self.key,
            "message": self.message,
            "consent": True,
            "method": "btc",
        }

        args.update(overrides)

        if "expected_binding" not in args:
            args["expected_binding"] = order_binding(
                args["request_id"],
                args["buyer"].pk,
                args["message"],
            )

        return prepare_customer_checkout(**args)

    def assert_no_checkout(self):
        self.assertEqual(BTCForeverOrder.objects.count(), 0)
        self.assertEqual(PaymentIntent.objects.count(), 0)

    def tearDown(self):
        self.assertEqual(BTCForeverPublication.objects.count(), 0)
        self.assertEqual(BTCForeverPaymentClaim.objects.count(), 0)

        self.assertFalse(
            PaymentIntent.objects.filter(
                paid_at__isnull=False
            ).exists()
        )

        self.assertFalse(
            PaymentIntent.objects.filter(
                status__in=["settled", "fulfilled"]
            ).exists()
        )

    def test_direct_btc_checkout(self):
        intent = self.checkout()

        order = BTCForeverOrder.objects.get(pk=self.key)

        self.assertEqual(order.status, "awaiting_payment")
        self.assertEqual(intent.amount, PRICE_USD)
        self.assertEqual(intent.currency, "USD")
        self.assertEqual(intent.settlement_source, "btcpay")
        self.assertEqual(intent.status, "created")
        self.assertEqual(order.message, self.message)
        self.assertIsNotNone(order.customer_authorized_at)

        self.assertEqual(
            order.customer_authorized_binding_sha256,
            order.binding_sha256,
        )

        self.assertIsNone(order.reviewer_id)
        self.assertIsNone(order.reviewed_at)
        self.assertEqual(order.approved_binding_sha256, "")
        self.assertIsNone(intent.credit_package_id)

        assert_approved(order)
        assert_payment_intent(order, intent)

        with self.assertRaises(BTCForeverError):
            assert_authorized(order)

    def test_direct_doge_checkout(self):
        intent = self.checkout(method="doge")
        order = BTCForeverOrder.objects.get(pk=self.key)

        self.assertEqual(order.payment_method, "doge")
        self.assertEqual(intent.settlement_source, "btcpay")
        self.assertEqual(intent.amount, PRICE_USD)

        assert_payment_intent(order, intent)

    def test_direct_sui_checkout(self):
        intent = self.checkout(method="sui")
        order = BTCForeverOrder.objects.get(pk=self.key)

        self.assertEqual(order.payment_method, "sui")
        self.assertEqual(intent.settlement_source, "sui")
        self.assertEqual(intent.amount, PRICE_USD)

        assert_payment_intent(order, intent)

    def test_duplicate_checkout_is_idempotent(self):
        first = self.checkout()
        second = self.checkout()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(BTCForeverOrder.objects.count(), 1)
        self.assertEqual(PaymentIntent.objects.count(), 1)

    def test_payment_rail_cannot_change(self):
        original = self.checkout(method="btc")

        with self.assertRaises(BTCForeverError):
            self.checkout(method="doge")

        order = BTCForeverOrder.objects.get(pk=self.key)

        self.assertEqual(order.payment_method, "btc")
        self.assertEqual(order.payment_intent_id, original.pk)
        self.assertEqual(PaymentIntent.objects.count(), 1)

    def test_foreign_customer_cannot_reuse_order(self):
        self.checkout()

        other = get_user_model().objects.create_user(
            username="foreigncustomer"
        )

        with self.assertRaises(BTCForeverError):
            self.checkout(buyer=other)

        self.assertEqual(PaymentIntent.objects.count(), 1)

    def test_changed_message_rejected(self):
        self.checkout()

        with self.assertRaises(BTCForeverError):
            self.checkout(message="Different exact message")

        self.assertEqual(PaymentIntent.objects.count(), 1)

    def test_wrong_message_binding_rejected(self):
        with self.assertRaises(BTCForeverError):
            self.checkout(expected_binding="0" * 64)

        self.assert_no_checkout()

    def test_consent_required(self):
        with self.assertRaises(BTCForeverError):
            self.checkout(consent=False)

        self.assert_no_checkout()

    def test_authentication_required(self):
        with self.assertRaises(BTCForeverError):
            self.checkout(
                buyer=AnonymousUser(),
                expected_binding="0" * 64,
            )

        self.assert_no_checkout()

    def test_inactive_buyer_rejected(self):
        self.buyer.is_active = False
        self.buyer.save(update_fields=["is_active"])

        with self.assertRaises(BTCForeverError):
            self.checkout()

        self.assert_no_checkout()

    def test_invalid_payment_method_rejected(self):
        with self.assertRaises(BTCForeverError):
            self.checkout(method="credits")

        self.assert_no_checkout()

    def test_overlength_message_rejected(self):
        with self.assertRaises(BTCForeverError):
            self.checkout(
                message="a" * 76,
                expected_binding="0" * 64,
            )

        self.assert_no_checkout()

    def test_each_checkout_gate_fails_closed(self):
        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    with self.assertRaises(BTCForeverError):
                        self.checkout()

                    self.assert_no_checkout()

    def test_inactive_product_rolls_back_order(self):
        self.product.is_active = False
        self.product.save(update_fields=["is_active"])

        with self.assertRaises(BTCForeverError):
            self.checkout()

        self.assert_no_checkout()

    def test_nonplatform_seller_rolls_back_order(self):
        self.profile.is_platform_account = False
        self.profile.save(update_fields=["is_platform_account"])

        with self.assertRaises(BTCForeverError):
            self.checkout()

        self.assert_no_checkout()

    def test_historical_operator_approval_preserved(self):
        operator = get_user_model().objects.create_user(
            username="historicaloperator",
            is_staff=True,
            is_superuser=True,
        )

        order = create_review_order(
            buyer=self.buyer,
            request_id=self.key,
            message=self.message,
            consent=True,
        )

        order = review_order(
            order_id=order.pk,
            reviewer=operator,
            expected_binding=order.binding_sha256,
            approve=True,
        )

        assert_approved(order)

        self.assertIsNone(order.customer_authorized_at)

        with self.assertRaises(BTCForeverError):
            self.checkout()

        self.assertEqual(PaymentIntent.objects.count(), 0)

    def test_rejected_legacy_order_not_reopened(self):
        operator = get_user_model().objects.create_user(
            username="rejectingoperator",
            is_staff=True,
            is_superuser=True,
        )

        order = create_review_order(
            buyer=self.buyer,
            request_id=self.key,
            message=self.message,
            consent=True,
        )

        review_order(
            order_id=order.pk,
            reviewer=operator,
            expected_binding=order.binding_sha256,
            approve=False,
        )

        with self.assertRaises(BTCForeverError):
            self.checkout()

        order.refresh_from_db()
        self.assertEqual(order.status, "rejected")
        self.assertEqual(PaymentIntent.objects.count(), 0)

    def test_tampered_customer_authorization_rejected(self):
        self.checkout()

        order = BTCForeverOrder.objects.get(pk=self.key)

        order.customer_authorized_binding_sha256 = "0" * 64

        with self.assertRaises(BTCForeverError):
            assert_approved(order)

    def test_mixed_customer_and_operator_approval_rejected(self):
        self.checkout()

        order = BTCForeverOrder.objects.get(pk=self.key)

        order.approved_binding_sha256 = order.binding_sha256

        with self.assertRaises(BTCForeverError):
            assert_approved(order)
