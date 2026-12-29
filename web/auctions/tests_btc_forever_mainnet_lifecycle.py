"""End-to-end service qualification with one durable order.

All Bitcoin interactions use synthetic fixtures only.
No real wallet, provider, blockchain or payment connection.
"""

import hashlib

from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_mainnet_funding as funding
from . import tests_btc_forever_mainnet_journal as journal
from . import tests_btc_forever_mainnet_submission as submission
from . import tests_btc_forever_mainnet_release as release

from .btc_forever_mainnet_submission import (
    submit_mainnet_publication,
)

from .btc_forever_mainnet_observation import (
    reconcile_mainnet_publication,
)

from .btc_forever_mainnet_release import (
    refresh_mainnet_public_release,
)

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_publication_transport import (
    BitcoinRPCError,
)

from .btc_forever_services import BTCForeverError
from .btc_forever_wall import public_receipt

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **funding.FLAGS,
    **submission.FLAGS,
    **release.FLAGS,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": True,
    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED": True,
    "BTC_FOREVER_MAINNET_OBSERVATION_ENABLED": True,
    "BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED": True,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
    "BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS": 3,
    "BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS": 3600,
}


@override_settings(**FLAGS)
class MainnetIntegratedLifecycleTests(TransactionTestCase):

    def setUp(self):
        self.order = journal.MainnetPreparationJournalTests.order(
            self
        )

        self.funding_rpc = funding.SyntheticFundingRPC(
            self.order
        )

        self.payment_claims = list(
            self.order.payment_claims.order_by("pk").values_list(
                "pk",
                "rail",
                "external_id",
            )
        )

        self.assertTrue(self.payment_claims)

        self.payment_intent_id = self.order.payment_intent_id

        self.payment_calls = []

        self.journal_id = None
        self.rpc = None
        self.transaction_binding = None

    def payment(self, current):
        self.payment_calls.append(current.pk)

        self.assertEqual(current.pk, self.order.pk)

        return journal.chain_proof(current)

    def prepare(self):
        self.journal_id = funding.ControlledFundingTests.fund(
            self,
            self.order,
            self.funding_rpc,
            reverify_payment=self.payment,
        )

        row = self.row()

        self.transaction_binding = (
            row.pk,
            row.network,
            row.txid,
            row.signed_hex,
            row.binding_sha256,
            row.message_sha256,
            row.op_return_vout,
            row.fee_sats,
        )

        self.reservations = list(
            row.inputs.order_by("pk").values_list(
                "pk",
                "network",
                "previous_txid",
                "previous_vout",
            )
        )

        self.assertEqual(
            [item[1:] for item in self.reservations],
            [("main", "b" * 64, 0)],
        )

        self.assertEqual(self.funding_rpc.signs, 1)

        self.assertNotIn(
            "sendrawtransaction",
            self.funding_rpc.calls,
        )

        # Continue with the same underlying synthetic node
        # and wallet fixture, including its funded transaction.
        self.rpc = submission.SyntheticSubmissionRPC(
            self.funding_rpc.fake,
            self.journal_id,
        )

        self.assertIs(
            self.rpc.fake,
            self.funding_rpc.fake,
        )

        self.assert_state("prepared", False)

        self.assertFalse(
            BTCForeverSubmissionAttempt.objects.filter(
                publication_id=self.journal_id
            ).exists()
        )

        self.assertIsNone(public_receipt(row.txid))

    def row(self):
        return BTCForeverPublication.objects.get(
            pk=self.journal_id
        )

    def attempt(self):
        return BTCForeverSubmissionAttempt.objects.get(
            publication_id=self.journal_id
        )

    def attempt_binding(self):
        attempt = self.attempt()

        return (
            attempt.pk,
            attempt.publication_id,
            attempt.txid,
            attempt.binding_sha256,
            attempt.signed_sha256,
            attempt.state,
            attempt.claimed_at,
            attempt.accepted_at,
        )

    def submit(self, **overrides):
        options = {
            "order_id": self.order.pk,
            "rpc": self.rpc,
            "reverify_payment": self.payment,
            "expected_wallet": "synthetic-publisher",
            "max_fee_sats": 1000,
            "max_fee_rate_sat_vb": 5,
            "min_input_confirmations": 2,
        }

        options.update(overrides)

        return submit_mainnet_publication(**options)

    def observe(self):
        return reconcile_mainnet_publication(
            order_id=self.order.pk,
            rpc=self.rpc,
            expected_wallet="synthetic-publisher",
        )

    def release(self, **overrides):
        options = {
            "order_id": self.order.pk,
            "rpc": self.rpc,
            "reverify_payment": self.payment,
            "expected_wallet": "synthetic-publisher",
            "min_confirmations": 3,
        }

        options.update(overrides)

        return refresh_mainnet_public_release(**options)

    def assert_state(self, status, visible):
        self.order.refresh_from_db()

        row = self.row()

        self.assertEqual(self.order.status, status)
        self.assertEqual(row.status, status)
        self.assertEqual(row.visible, visible)

        self.assertEqual(
            self.order.payment_intent_id,
            self.payment_intent_id,
        )

        self.assertEqual(
            list(
                self.order.payment_claims.order_by("pk")
                .values_list(
                    "pk",
                    "rail",
                    "external_id",
                )
            ),
            self.payment_claims,
        )

        self.assertEqual(
            (
                row.pk,
                row.network,
                row.txid,
                row.signed_hex,
                row.binding_sha256,
                row.message_sha256,
                row.op_return_vout,
                row.fee_sats,
            ),
            self.transaction_binding,
        )

        self.assertEqual(
            list(
                row.inputs.order_by("pk").values_list(
                    "pk",
                    "network",
                    "previous_txid",
                    "previous_vout",
                )
            ),
            self.reservations,
        )

        self.assertEqual(self.funding_rpc.signs, 1)

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order=self.order
            ).count(),
            1,
        )

        if status != "confirmed":
            self.assertEqual(row.confirmations, 0)
            self.assertIsNone(row.block_height)
            self.assertEqual(row.block_hash, "")
            self.assertIsNone(row.verified_at)

        return row

    def assert_exact_attempt(self, state):
        row = self.row()
        attempt = self.attempt()

        self.assertEqual(attempt.state, state)
        self.assertEqual(attempt.txid, row.txid)
        self.assertEqual(
            attempt.binding_sha256,
            row.binding_sha256,
        )

        self.assertEqual(
            attempt.signed_sha256,
            hashlib.sha256(
                bytes.fromhex(row.signed_hex)
            ).hexdigest(),
        )

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects.filter(
                publication=row
            ).count(),
            1,
        )

        self.assertEqual(self.rpc.sends, [row.signed_hex])

        if state == "claimed":
            self.assertIsNone(attempt.accepted_at)
        else:
            self.assertIsNotNone(attempt.accepted_at)

        return self.attempt_binding()

    def test_complete_funding_submission_release_and_reorganization(self):
        self.prepare()

        self.assertEqual(self.submit(), "submitted")
        self.assert_state("submitted", False)

        attempt_before = self.assert_exact_attempt("accepted")

        self.assertEqual(self.observe(), "submitted")
        self.assertFalse(self.release())

        self.assertIsNone(
            public_receipt(self.rpc.txid)
        )

        # First confirmation observation is below the
        # explicitly configured public release threshold.
        self.rpc.height = 899999
        self.rpc.confirmations = 2
        self.rpc.confirmed()

        self.assertFalse(self.release())

        row = self.assert_state("confirmed", False)

        self.assertEqual(row.confirmations, 2)
        self.assertIsNone(public_receipt(row.txid))

        # Advance the synthetic active chain by one block.
        self.rpc.fake.chain["blocks"] = 900001
        self.rpc.fake.chain["headers"] = 900001
        self.rpc.fake.chain["bestblockhash"] = "c" * 64

        self.rpc.confirmations = 3
        self.rpc.confirmed()

        self.assertTrue(self.release())

        row = self.assert_state("confirmed", True)

        calls_before = list(self.rpc.calls)

        receipt = public_receipt(row.txid)

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["message"], self.order.message)
        self.assertEqual(receipt["txid"], row.txid)
        self.assertEqual(receipt["confirmations"], 3)
        self.assertEqual(receipt["block_hash"], row.block_hash)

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

        self.assertEqual(self.rpc.calls, calls_before)

        # Simulate an active-chain displacement.
        self.rpc.wallet_tx = None
        self.rpc.active_block = "f" * 64

        self.rpc.fake.chain["bestblockhash"] = "9" * 64

        self.assertFalse(self.release())
        self.assert_state("reorg", False)

        self.assertIsNone(public_receipt(row.txid))
        self.assertEqual(self.attempt_binding(), attempt_before)

        # The very same transaction is independently
        # confirmed on the replacement active chain.
        self.rpc.confirmed(block="f" * 64)

        self.assertTrue(self.release())

        row = self.assert_state("confirmed", True)

        self.assertEqual(row.block_hash, "f" * 64)
        self.assertIsNotNone(public_receipt(row.txid))

        # A mismatched current payment proof must revoke
        # visibility even after a successful reconfirmation.
        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.release(
                reverify_payment=lambda current:
                    journal.chain_proof(
                        current, [journal.SECOND]
                    )
            )

        self.assert_state("confirmed", False)

        self.assertIsNone(public_receipt(row.txid))
        self.assertEqual(self.attempt_binding(), attempt_before)

        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assertEqual(self.funding_rpc.signs, 1)

        print("PASS: Full synthetic funding-to-release lifecycle")
        print("PASS: Reorganization and payment revocation")
        print("PASS: One signing, one submission, one reservation")

    def test_acknowledgment_interruption_recovers_same_funded_transaction(self):
        self.prepare()

        self.rpc.mode = "after"

        with self.assertRaises(ConnectionError):
            self.submit()

        self.assert_state("prepared", False)

        attempt_before = self.assert_exact_attempt("claimed")

        self.assertEqual(self.observe(), "submitted")
        self.assert_state("submitted", False)

        # An existing claim cannot authorize another send.
        self.assertEqual(self.submit(), "submitted")

        self.assertEqual(self.rpc.sends, ["abcd"])

        self.rpc.confirmed()

        self.assertEqual(self.observe(), "confirmed")
        self.assert_state("confirmed", False)

        self.assertTrue(self.release())
        self.assert_state("confirmed", True)

        self.assertIsNotNone(
            public_receipt(self.rpc.txid)
        )

        self.assertEqual(self.attempt_binding(), attempt_before)

        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assertEqual(self.funding_rpc.signs, 1)

        print("PASS: Interrupted acknowledgment recovered")
        print("PASS: Original funding input and claim retained")
        print("PASS: No duplicate synthetic submission")

    def test_uncertain_submission_keeps_input_reserved_against_other_order(self):
        self.prepare()

        self.rpc.mode = "before"

        with self.assertRaises(BitcoinRPCError):
            self.submit()

        attempt_before = self.assert_exact_attempt("claimed")

        self.rpc.mode = "accepted"

        self.assertEqual(self.submit(), "prepared")

        self.assertFalse(self.release())
        self.assert_state("prepared", False)

        self.assertIsNone(
            public_receipt(self.rpc.txid)
        )

        other = journal.MainnetPreparationJournalTests.order(
            self,
            identities=[journal.SECOND],
        )

        competing_rpc = funding.SyntheticFundingRPC(
            other,
            txid="1" * 64,
        )

        with self.assertRaises(PublicationPreparationError):
            funding.ControlledFundingTests.fund(
                self,
                other,
                competing_rpc,
                reverify_payment=lambda current:
                    journal.chain_proof(
                        current, [journal.SECOND]
                    ),
            )

        self.assertEqual(competing_rpc.signs, 0)

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=other
            ).exists()
        )

        self.assertEqual(
            BTCForeverPublicationInput.objects.filter(
                network="main",
                previous_txid="b" * 64,
                previous_vout=0,
            ).count(),
            1,
        )

        self.assertEqual(self.attempt_binding(), attempt_before)
        self.assertEqual(self.rpc.sends, ["abcd"])

        print("PASS: Uncertain submission never automatically retried")
        print("PASS: Competing synthetic funding input rejected")

    def test_independent_operation_flags_preserve_existing_journal(self):
        self.prepare()

        before = list(self.rpc.calls)

        with self.settings(
            BTC_FOREVER_MAINNET_SUBMISSION_ENABLED=False
        ):
            with self.assertRaises(PublicationPreparationError):
                self.submit()

        self.assertEqual(self.rpc.calls, before)

        self.assertFalse(
            BTCForeverSubmissionAttempt.objects.filter(
                publication_id=self.journal_id
            ).exists()
        )

        self.assertEqual(self.observe(), "prepared")
        self.assert_state("prepared", False)

        self.assertEqual(self.submit(), "submitted")

        attempt_before = self.assert_exact_attempt("accepted")

        self.rpc.confirmed()

        self.assertEqual(self.observe(), "confirmed")
        self.assert_state("confirmed", False)

        before = list(self.rpc.calls)

        with self.settings(
            BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED=False
        ):
            with self.assertRaises(PublicationPreparationError):
                self.release()

        self.assertEqual(self.rpc.calls, before)
        self.assertIsNone(public_receipt(self.rpc.txid))

        self.assertTrue(self.release())
        self.assert_state("confirmed", True)

        self.assertEqual(self.attempt_binding(), attempt_before)
        self.assertEqual(self.rpc.sends, ["abcd"])

        print("PASS: Independent submission and release gates")
        print("PASS: Durable journal preserved throughout")
