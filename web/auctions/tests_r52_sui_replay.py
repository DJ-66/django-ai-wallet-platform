from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import PaymentIntent
from .sui_payment_services import (
    SuiPaymentSettlementError,
    settle_sui_payment,
)


class SuiReplayProtectionTests(TestCase):
    recipient = "0x" + "3" * 64
    digest = "isolated-replay-fixture"
    amount = 1000000000

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="r52-replay-buyer"
        )

    def intent(self, service=""):
        return PaymentIntent.objects.create(
            user=self.user,
            purpose="platform_service",
            status="created",
            amount="20.00",
            currency="USD",
            settlement_source=PaymentIntent.SETTLEMENT_SUI,
            metadata={
                "service": service,
                "payment_method": "sui",
                "sui_recipient_address": self.recipient,
                "sui_required_mist": str(self.amount),
                "sui_quote_expires_at": (
                    timezone.now() + timedelta(minutes=10)
                ).isoformat(),
            },
        )

    def settle(self, intent):
        return settle_sui_payment(
            payment_intent_id=intent.pk,
            tx_digest=self.digest,
            recipient_address=self.recipient,
            minimum_amount_mist=self.amount,
        )

    def proof(self):
        return {
            "verification": {
                "network": "mainnet",
                "tx_digest": self.digest,
                "recipient_address": self.recipient,
                "success": True,
                "sufficient": True,
                "received_mist": str(self.amount),
            }
        }

    @patch("auctions.sui_payment_services.verify_sui_payment")
    def test_same_digest_cannot_settle_two_intents(self, verify):
        first = self.intent()
        second = self.intent()
        verify.return_value = self.proof()

        _, changed = self.settle(first)
        self.assertTrue(changed)

        with self.assertRaises(SuiPaymentSettlementError):
            self.settle(second)

        second.refresh_from_db()
        self.assertEqual(second.status, "created")
        self.assertIsNone(second.paid_at)
        self.assertEqual(verify.call_count, 1)

    @patch("auctions.sui_payment_services.verify_sui_payment")
    def test_same_intent_retry_is_idempotent(self, verify):
        intent = self.intent()
        verify.return_value = self.proof()

        _, changed = self.settle(intent)
        self.assertTrue(changed)

        _, changed = self.settle(intent)
        self.assertFalse(changed)
        self.assertEqual(verify.call_count, 1)

    @patch("auctions.sui_payment_services.verify_sui_payment")
    def test_bakery_rejects_legacy_settlement(self, verify):
        intent = self.intent("coin_bakery_creation")

        with self.assertRaises(SuiPaymentSettlementError):
            self.settle(intent)

        verify.assert_not_called()
        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
