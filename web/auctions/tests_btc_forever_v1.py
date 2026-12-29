import uuid

from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings

from .btc_forever_contract import (
    message_bytes, message_digest, op_return_script,
)
from .btc_forever_services import (
    BTCForeverError, assert_approved,
    create_review_order, review_order,
    prepare_payment_intent,
)
from .models import BTCForeverOrder, PaymentIntent
from .payment_policy import required_btcpay_confirmations


class BTCForeverContractTests(SimpleTestCase):

    def test_exact_utf8_boundary(self):
        self.assertEqual(len(message_bytes("a" * 75)), 75)
        self.assertEqual(len(message_bytes("é" * 37 + "a")), 75)

        with self.assertRaises(ValueError):
            message_bytes("é" * 38)

    def test_preserves_exact_unicode(self):
        self.assertNotEqual(
            message_digest("é"),
            message_digest("e\u0301"),
        )

    def test_op_return_size(self):
        script = op_return_script("a" * 75)
        self.assertEqual(script, b"\x6a\x4b" + b"a" * 75)

    def test_zero_conf_policy_is_scoped(self):
        intent = SimpleNamespace(
            amount=Decimal("7.00"),
            currency="USD",
            metadata={"payment_method": "btc"},
        )

        self.assertEqual(required_btcpay_confirmations(intent), 0)

        intent.metadata["service"] = "btc_forever_publication"

        self.assertEqual(required_btcpay_confirmations(intent), 1)


@override_settings(BTC_FOREVER_ENABLED=True)
class BTCForeverOrderTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="btcforeverbuyer"
        )

        self.operator = User.objects.create_user(
            username="btcforeveroperator",
            is_staff=True,
            is_superuser=True,
        )

        self.key = uuid.uuid4()

    def create_order(self):
        return create_review_order(
            buyer=self.buyer,
            request_id=self.key,
            message="420 Happy 80th Bday Grandma !",
            consent=True,
        )

    def test_exact_request_idempotency(self):
        first = self.create_order()
        second = self.create_order()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(BTCForeverOrder.objects.count(), 1)
        self.assertEqual(PaymentIntent.objects.count(), 0)

    def test_changed_message_same_key_rejected(self):
        self.create_order()

        with self.assertRaises(BTCForeverError):
            create_review_order(
                buyer=self.buyer,
                request_id=self.key,
                message="Changed message",
                consent=True,
            )

    def test_explicit_review_required(self):
        order = self.create_order()

        with self.assertRaises(BTCForeverError):
            assert_approved(order)

        self.assertEqual(order.status, "review")

    def test_review_binds_exact_content(self):
        order = self.create_order()

        reviewed = review_order(
            order_id=order.pk,
            reviewer=self.operator,
            expected_binding=order.binding_sha256,
            approve=True,
        )

        self.assertEqual(reviewed.status, "approved")
        assert_approved(reviewed)

        reviewed.message = "Modified after approval"

        with self.assertRaises(BTCForeverError):
            assert_approved(reviewed)

    @override_settings(
        BTC_FOREVER_CHECKOUT_ENABLED=False,
        BTC_FOREVER_PUBLICATION_ENABLED=False,
    )
    def test_checkout_disabled(self):
        order = self.create_order()

        with self.assertRaises(BTCForeverError):
            prepare_payment_intent(
                buyer=self.buyer,
                order_id=order.pk,
            )

        self.assertEqual(PaymentIntent.objects.count(), 0)
