"""Synthetic wallet and checkpoint proofs only."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone
from django.contrib.auth import get_user_model

from . import tests_btc_forever_payment_verification as fixtures
from .btc_forever_services import BTCForeverError
from .btc_forever_sui_verification import (
    ATTEMPT,
    begin_sui_attempt,
    verify_sui_order,
)
from .models import PaymentIntent


MODULE = "auctions.btc_forever_sui_verification"


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_SUI_VERIFICATION_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
)
class BTCForeverSuiProofTests(TestCase):

    def setUp(self):
        self.order, _, _ = (
            fixtures.BTCForeverProviderTests.fixture(
                self, "sui"
            )
        )

        self.intent = self.order.payment_intent
        self.buyer = self.order.buyer

        self.payer = "0x" + "a" * 64
        self.recipient = "0x" + "b" * 64
        self.digest = "A" * 43

        now = timezone.now()

        self.order.status = "awaiting_payment"
        self.order.save(update_fields=["status"])

        self.intent.status = "created"
        self.intent.settlement_source = "sui"
        self.intent.btcpay_invoice_id = None
        self.intent.paid_at = None

        self.intent.metadata.update({
            "sui_network": "mainnet",
            "sui_recipient_address": self.recipient,
            "sui_required_mist": "1000000000",
            "sui_quoted_at": (
                now - timedelta(minutes=1)
            ).isoformat(),
            "sui_quote_expires_at": (
                now + timedelta(minutes=5)
            ).isoformat(),
        })

        self.intent.save()

    def begin(self):
        return begin_sui_attempt(
            buyer=self.buyer,
            order_id=self.order.pk,
            payer_address=self.payer,
            expected_recipient=self.recipient,
            expected_amount="1000000000",
        )

    def proof(self):
        return {
            "verification": {
                "network": "mainnet",
                "tx_digest": self.digest,
                "sender_address": self.payer,
                "recipient_address": self.recipient,
                "coin_type": "0x2::sui::SUI",
                "success": True,
                "sufficient": True,
                "received_mist": "1000000000",
                "minimum_amount_mist": "1000000000",
                "checkpoint_timestamp_ms": str(
                    int(timezone.now().timestamp() * 1000)
                    + 1000
                ),
            }
        }

    def verify(self, response=None, signature_valid=True):
        with patch(
            MODULE + ".verify_personal_message",
            return_value={
                "valid": signature_valid,
                "signer_address": self.payer,
            },
        ), patch(
            MODULE + ".verify_sui_payment",
            return_value=(
                self.proof() if response is None
                else response
            ),
        ) as verifier:

            result = verify_sui_order(
                buyer=self.buyer,
                order_id=self.order.pk,
                tx_digest=self.digest,
                payer_address=self.payer,
                signature="synthetic-signature",
            )

            verifier.assert_called_once_with(
                tx_digest=self.digest,
                recipient_address=self.recipient,
                minimum_amount_mist=1000000000,
                require_checkpoint=True,
            )

        return result

    def test_frozen_attempt_is_idempotent(self):
        self.assertEqual(self.begin(), self.begin())

        self.intent.refresh_from_db()

        self.assertEqual(
            self.intent.metadata[ATTEMPT]["payer_address"],
            self.payer,
        )

    def test_wrong_wallet_cannot_replace_attempt(self):
        self.begin()

        with self.assertRaises(BTCForeverError):
            begin_sui_attempt(
                buyer=self.buyer,
                order_id=self.order.pk,
                payer_address="0x" + "d" * 64,
                expected_recipient=self.recipient,
                expected_amount="1000000000",
            )

    def test_verified_proof_never_settles(self):
        self.begin()

        report = self.verify()

        self.assertTrue(report["wallet_verified"])
        self.assertTrue(report["checkpoint_verified"])
        self.assertFalse(
            report["publication_authorized"]
        )

        self.intent.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(self.intent.status, "created")
        self.assertEqual(
            self.order.status, "awaiting_payment"
        )
        self.assertIsNone(self.order.paid_at)
        self.assertIsNone(self.intent.paid_at)

    def test_invalid_wallet_signature_rejected(self):
        self.begin()

        with self.assertRaises(BTCForeverError):
            self.verify(signature_valid=False)

    def test_wrong_chain_or_payment_fields_rejected(self):
        self.begin()

        for key, value in (
            ("network", "testnet"),
            ("tx_digest", "B" * 43),
            ("sender_address", "0x" + "d" * 64),
            ("recipient_address", "0x" + "e" * 64),
            ("coin_type", "0x3::fake::TOKEN"),
            ("received_mist", "999999999"),
            ("minimum_amount_mist", "1"),
            ("success", False),
        ):
            with self.subTest(key=key):
                response = self.proof()
                response["verification"][key] = value

                with self.assertRaises(BTCForeverError):
                    self.verify(response)

    def test_missing_or_late_checkpoint_rejected(self):
        self.begin()

        response = self.proof()
        response["verification"].pop(
            "checkpoint_timestamp_ms"
        )

        with self.assertRaises(BTCForeverError):
            self.verify(response)

        response = self.proof()
        response["verification"][
            "checkpoint_timestamp_ms"
        ] = str(
            int(
                (
                    timezone.now() + timedelta(hours=1)
                ).timestamp() * 1000
            )
        )

        with self.assertRaises(BTCForeverError):
            self.verify(response)

    def test_digest_already_claimed_rejected(self):
        self.begin()

        PaymentIntent.objects.create(
            user=self.buyer,
            purpose="platform_service",
            amount="7.00",
            settlement_source="sui",
            settlement_reference=self.digest,
            status="settled",
        )

        with self.assertRaises(BTCForeverError):
            self.verify()

    def test_foreign_buyer_rejected(self):
        self.begin()

        other = get_user_model().objects.create_user(
            username=f"other-{uuid4()}"
        )

        with patch(
            MODULE + ".verify_personal_message"
        ) as verifier:

            with self.assertRaises(BTCForeverError):
                verify_sui_order(
                    buyer=other,
                    order_id=self.order.pk,
                    tx_digest=self.digest,
                    payer_address=self.payer,
                    signature="synthetic-signature",
                )

            verifier.assert_not_called()

    @override_settings(
        BTC_FOREVER_SUI_VERIFICATION_ENABLED=False
    )
    def test_disabled_service_rejects_checkout(self):
        with self.assertRaises(BTCForeverError):
            self.begin()
