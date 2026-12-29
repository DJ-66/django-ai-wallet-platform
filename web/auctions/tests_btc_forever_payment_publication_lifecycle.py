"""Integrated payment reverification and publication qualification.

Uses qualified synthetic payment readers and publication RPC fixtures.
No live providers, blockchain connections, external wallets or real funds.
"""

from django.conf import settings
from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_mainnet_lifecycle as lifecycle
from . import tests_btc_forever_payment_reverification as payment
from . import tests_btc_forever_mainnet_funding as funding

from .btc_forever_chain_verification import ChainPaymentError
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_services import BTCForeverError
from .btc_forever_wall import public_receipt

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **lifecycle.FLAGS,
    **payment.FLAGS,
    "BTC_FOREVER_PUBLICATION_ENABLED": True,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
    "BTC_FOREVER_PAYMENT_REVERIFICATION_ENABLED": True,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": True,
    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED": True,
    "BTC_FOREVER_MAINNET_OBSERVATION_ENABLED": True,
    "BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED": True,
    "BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS": 3,
    "BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS": 3600,
}


REJECTED = (
    BTCForeverError,
    ChainPaymentError,
    PublicationPreparationError,
)


@override_settings(**FLAGS)
class PaymentPublicationLifecycleTests(TransactionTestCase):

    # Reuse qualified helpers without inheriting their test methods.
    snapshot = payment.PaymentReverificationTests.snapshot
    btcpay_fixture = payment.PaymentReverificationTests.btcpay_fixture
    sui_fixture = payment.PaymentReverificationTests.sui_fixture
    verify_btc = payment.PaymentReverificationTests.verify_btc
    verify_sui = payment.PaymentReverificationTests.verify_sui

    prepare = lifecycle.MainnetIntegratedLifecycleTests.prepare
    row = lifecycle.MainnetIntegratedLifecycleTests.row
    attempt = lifecycle.MainnetIntegratedLifecycleTests.attempt
    attempt_binding = lifecycle.MainnetIntegratedLifecycleTests.attempt_binding
    submit = lifecycle.MainnetIntegratedLifecycleTests.submit
    observe = lifecycle.MainnetIntegratedLifecycleTests.observe
    release = lifecycle.MainnetIntegratedLifecycleTests.release
    assert_exact_attempt = (
        lifecycle.MainnetIntegratedLifecycleTests.assert_exact_attempt
    )

    def initialize(self, rail):
        self.rail = rail

        if rail == "sui":
            # Preserve the qualified synthetic fixture's initial
            # checkout/publication scope and restore service flags.
            with self.settings(
                BTC_FOREVER_PUBLICATION_ENABLED=False
            ):
                self.fixture = self.sui_fixture()
        else:
            self.fixture = self.btcpay_fixture(rail)

        self.order = self.fixture[0]

        self.assertFalse(
            settings.BTC_FOREVER_CHECKOUT_ENABLED
        )
        self.assertTrue(
            settings.BTC_FOREVER_PUBLICATION_ENABLED
        )

        self.funding_rpc = funding.SyntheticFundingRPC(
            self.order,
            txid="7" * 64,
        )

        self.payment_claims = list(
            self.order.payment_claims.order_by("pk")
            .values_list("pk", "rail", "external_id")
        )

        self.assertTrue(self.payment_claims)

        self.payment_intent_id = self.order.payment_intent_id
        self.original_payment_state = self.snapshot(
            self.order
        )[1:3]

        self.payment_calls = []
        self.payment_reads = []
        self.journal_id = None
        self.rpc = None
        self.transaction_binding = None

    def payment(self, current):
        self.assertEqual(current.pk, self.order.pk)

        self.payment_calls.append(current.pk)

        # Use the current durable order passed by each service,
        # never substitute an earlier authorization snapshot.
        fixture = (current, *self.fixture[1:])

        if self.rail == "sui":
            proof = self.verify_sui(
                fixture,
                calls=self.payment_reads,
            )

            self.assertTrue(proof["wallet_verified"])
            self.assertTrue(proof["checkpoint_verified"])
        else:
            proof = self.verify_btc(
                fixture,
                calls=self.payment_reads,
            )

            self.assertTrue(proof["provider_verified"])
            self.assertTrue(proof["chain_verified"])
            self.assertEqual(
                proof["rail"],
                self.rail.upper() + "-CHAIN",
            )

        self.assertFalse(proof["publication_authorized"])

        return proof

    def assert_payment_preserved(self):
        self.assertEqual(
            self.snapshot(self.order)[1:3],
            self.original_payment_state,
        )

        self.assertFalse(
            settings.BTC_FOREVER_CHECKOUT_ENABLED
        )

    def assert_state(self, status, visible):
        row = lifecycle.MainnetIntegratedLifecycleTests.assert_state(
            self,
            status,
            visible,
        )

        self.assert_payment_preserved()

        return row

    def fresh_stage(self, operation):
        before = len(self.payment_reads)
        callbacks = len(self.payment_calls)

        result = operation()

        self.assertGreater(
            len(self.payment_reads),
            before,
        )

        self.assertGreater(
            len(self.payment_calls),
            callbacks,
        )

        self.assert_payment_preserved()

        return result

    def assert_fresh_rejection(self, operation):
        before = len(self.payment_reads)
        callbacks = len(self.payment_calls)

        with self.assertRaises(REJECTED):
            operation()

        self.assertGreater(
            len(self.payment_reads),
            before,
        )

        self.assertGreater(
            len(self.payment_calls),
            callbacks,
        )

        self.assert_payment_preserved()

    def assert_no_publication(self):
        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=self.order
            ).exists()
        )

        self.assertEqual(
            BTCForeverPublicationInput.objects.count(),
            0,
        )

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects.count(),
            0,
        )

        self.assertEqual(self.funding_rpc.signs, 0)

        self.assertNotIn(
            "sendrawtransaction",
            self.funding_rpc.calls,
        )

    def assert_no_submission(self):
        self.assertFalse(
            BTCForeverSubmissionAttempt.objects.filter(
                publication_id=self.journal_id
            ).exists()
        )

        self.assertEqual(self.rpc.sends, [])
        self.assert_state("prepared", False)

        self.assertIsNone(
            public_receipt(self.row().txid)
        )

    def complete_after_preparation(self):
        self.assertEqual(
            self.fresh_stage(self.submit),
            "submitted",
        )

        self.assert_state("submitted", False)

        attempt_before = self.assert_exact_attempt(
            "accepted"
        )

        self.rpc.confirmed()

        self.assertEqual(
            self.observe(),
            "confirmed",
        )

        self.assert_state("confirmed", False)

        self.assertIsNone(
            public_receipt(self.row().txid)
        )

        self.assertTrue(
            self.fresh_stage(self.release)
        )

        row = self.assert_state("confirmed", True)

        self.assertGreaterEqual(row.confirmations, 3)

        payment_reads = list(self.payment_reads)
        publication_calls = list(self.rpc.calls)

        receipt = public_receipt(row.txid)

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["txid"], row.txid)
        self.assertEqual(
            receipt["message"],
            self.order.message,
        )

        for private in (
            "signed_hex",
            "order_id",
            "buyer_id",
            "payment_intent_id",
            "binding_sha256",
            "payment_claims",
            "inputs",
        ):
            self.assertNotIn(private, receipt)

        self.assertEqual(
            self.payment_reads,
            payment_reads,
        )

        self.assertEqual(
            self.rpc.calls,
            publication_calls,
        )

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(self.funding_rpc.signs, 1)
        self.assertEqual(
            self.rpc.sends,
            [row.signed_hex],
        )

        self.assertEqual(row.inputs.count(), 1)
        self.assert_payment_preserved()

        return attempt_before

    def complete(self):
        self.fresh_stage(self.prepare)
        return self.complete_after_preparation()

    def assert_revoked(self, attempt_before):
        self.assert_fresh_rejection(self.release)

        row = self.assert_state("confirmed", False)

        self.assertIsNone(public_receipt(row.txid))

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [row.signed_hex],
        )

        self.assertEqual(self.funding_rpc.signs, 1)
        self.assertEqual(row.inputs.count(), 1)
        self.assert_payment_preserved()

    def test_btc_payment_through_public_release(self):
        self.initialize("btc")
        self.complete()

        self.assertIn(
            (
                "invoice",
                self.order.payment_intent.btcpay_invoice_id,
            ),
            self.payment_reads,
        )

        self.assertIn(
            ("getrawtransaction", "a" * 64, 1),
            self.payment_reads,
        )

        print(
            "PASS: BTC fresh payment-to-publication lifecycle"
        )

    def test_doge_payment_through_public_release(self):
        self.initialize("doge")
        self.complete()

        self.assertIn(
            ("getrawtransaction", "a" * 64, 1),
            self.payment_reads,
        )

        print(
            "PASS: DOGE fresh payment-to-publication lifecycle"
        )

    def test_sui_payment_through_public_release(self):
        self.initialize("sui")
        self.complete()

        self.assertGreaterEqual(
            len(self.payment_reads),
            3,
        )

        for request in self.payment_reads:
            self.assertEqual(request, {
                "tx_digest": self.digest,
                "recipient_address": self.recipient,
                "minimum_amount_mist": 1000000000,
                "require_checkpoint": True,
            })

        print(
            "PASS: SUI fresh payment-to-publication lifecycle"
        )

    def test_btc_changed_invoice_blocks_funding_and_submission(self):
        self.initialize("btc")

        invoice = self.fixture[1]
        original_status = invoice["status"]

        invoice["status"] = "New"

        self.assert_fresh_rejection(self.prepare)
        self.assert_no_publication()

        invoice["status"] = original_status

        self.fresh_stage(self.prepare)

        invoice["status"] = "New"

        self.assert_fresh_rejection(self.submit)
        self.assert_no_submission()

        invoice["status"] = original_status

        attempt_before = self.complete_after_preparation()

        # Payment becomes invalid after public release.
        invoice["status"] = "New"

        self.assert_revoked(attempt_before)

        print(
            "PASS: Changed BTC invoice blocks funding and submission"
        )

        print(
            "PASS: Changed BTC invoice revokes public visibility"
        )

    def test_doge_payment_chain_displacement_revokes_visibility(self):
        self.initialize("doge")

        attempt_before = self.complete()

        responses = self.fixture[3]
        key = ("getblockhash", 102)

        original_hash = responses[key]

        try:
            responses[key] = "e" * 64

            self.assert_revoked(attempt_before)
        finally:
            responses[key] = original_hash

        # Restored active-chain evidence permits a fresh release
        # without another signing or submission attempt.
        self.assertTrue(
            self.fresh_stage(self.release)
        )

        self.assert_state("confirmed", True)

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [self.row().signed_hex],
        )

        print(
            "PASS: DOGE payment-chain displacement revokes visibility"
        )

        print(
            "PASS: DOGE payment recovery never resubmits publication"
        )

    def test_sui_changed_checkpoint_blocks_submission_and_revokes(self):
        self.initialize("sui")

        self.fresh_stage(self.prepare)

        verification = self.fixture[1]["verification"]

        original_recipient = verification[
            "recipient_address"
        ]

        verification["recipient_address"] = (
            "0x" + "d" * 64
        )

        self.assert_fresh_rejection(self.submit)
        self.assert_no_submission()

        verification["recipient_address"] = (
            original_recipient
        )

        attempt_before = self.complete_after_preparation()

        verification["recipient_address"] = (
            "0x" + "d" * 64
        )

        self.assert_revoked(attempt_before)

        verification["recipient_address"] = (
            original_recipient
        )

        self.assertTrue(
            self.fresh_stage(self.release)
        )

        self.assert_state("confirmed", True)

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [self.row().signed_hex],
        )

        print(
            "PASS: Invalid SUI checkpoint blocks submission"
        )

        print(
            "PASS: Invalid SUI checkpoint revokes visibility"
        )

        print(
            "PASS: Durable payment and publication history preserved"
        )
