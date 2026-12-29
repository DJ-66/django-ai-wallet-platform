"""Synthetic submission acknowledgment and PostgreSQL durability tests.

No Bitcoin network service, real funds, or signing credentials.
"""

from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections, connections
from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_mainnet_journal as fixtures
from . import tests_btc_forever_mainnet_observation as observations

from .btc_forever_mainnet_observation import OBSERVATION_METHODS
from .btc_forever_mainnet_publisher import READ_ONLY_METHODS

from .btc_forever_mainnet_submission import (
    submit_mainnet_publication,
)

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_publication_transport import BitcoinRPCError

from .btc_forever_services import BTCForeverError

from .models import (
    BTCForeverPublication,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **observations.FLAGS,
    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED": True,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": False,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
}


def independently_read_claim(journal_id):
    close_old_connections()

    try:
        return BTCForeverSubmissionAttempt.objects.values_list(
            "state", "accepted_at"
        ).get(publication_id=journal_id)

    finally:
        connections.close_all()


class SyntheticSubmissionRPC(observations.SyntheticObservationRPC):

    def __init__(self, fake, journal_id, sends=None):
        super().__init__(fake)

        self.journal_id = journal_id
        self.sends = sends if sends is not None else []
        self.mode = "accepted"

    def __call__(self, method, *args):

        if method == "sendrawtransaction":
            assert args == ("abcd",)

            # A separate PostgreSQL connection must see the
            # committed claim before synthetic acceptance.
            with ThreadPoolExecutor(max_workers=1) as pool:
                state, accepted_at = pool.submit(
                    independently_read_claim,
                    self.journal_id,
                ).result(timeout=15)

            assert state == "claimed"
            assert accepted_at is None

            self.sends.append(args[0])

            if self.mode == "before":
                raise BitcoinRPCError(-28)

            if self.mode == "wrong":
                return "0" * 64

            self.mempool = {"vsize": 100}

            if self.mode == "after":
                raise ConnectionError(
                    "Synthetic interruption after acceptance"
                )

            return self.txid

        if method in OBSERVATION_METHODS:
            return super().__call__(method, *args)

        assert method in READ_ONLY_METHODS, method

        self.calls.append(method)

        return self.fake.rpc(method, *args)


@override_settings(**FLAGS)
class MainnetControlledSubmissionTests(TransactionTestCase):

    def setUp(self):
        helper = fixtures.MainnetPreparationJournalTests

        self.order = helper.order(self)
        self.fake = helper.synthetic_rpc(self, self.order)

        self.journal_id = helper.prepare(
            self, self.order, self.fake
        )

        self.rpc = SyntheticSubmissionRPC(
            self.fake, self.journal_id
        )

        self.reserved = list(
            self.row().inputs.values_list(
                "pk",
                "network",
                "previous_txid",
                "previous_vout",
            )
        )

    def row(self):
        return BTCForeverPublication.objects.get(
            pk=self.journal_id
        )

    def attempt(self):
        return BTCForeverSubmissionAttempt.objects.get(
            publication_id=self.journal_id
        )

    def submit(self, **overrides):
        options = {
            "order_id": self.order.pk,
            "rpc": self.rpc,
            "reverify_payment": fixtures.chain_proof,
            "expected_wallet": "synthetic-publisher",
            "max_fee_sats": 1000,
            "max_fee_rate_sat_vb": 5,
            "min_input_confirmations": 2,
        }

        options.update(overrides)

        return submit_mainnet_publication(**options)

    def assert_state(self, expected):
        self.order.refresh_from_db()
        row = self.row()

        self.assertEqual(self.order.status, expected)
        self.assertEqual(row.status, expected)
        self.assertFalse(row.visible)
        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(row.txid, self.rpc.txid)

        self.assertEqual(
            list(row.inputs.values_list(
                "pk",
                "network",
                "previous_txid",
                "previous_vout",
            )),
            self.reserved,
        )

    def assert_no_attempt(self):
        self.assertFalse(
            BTCForeverSubmissionAttempt.objects.filter(
                publication_id=self.journal_id
            ).exists()
        )

        self.assertEqual(self.rpc.sends, [])

    @override_settings(
        BTC_FOREVER_MAINNET_SUBMISSION_ENABLED=False
    )
    def test_disabled_before_any_rpc(self):
        with self.assertRaises(PublicationPreparationError):
            self.submit()

        self.assertEqual(self.rpc.calls, [])
        self.assert_no_attempt()
        self.assert_state("prepared")

    def test_unauthorized_order_rejected(self):
        other = fixtures.MainnetPreparationJournalTests.order(
            self,
            authorized=False,
        )

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.submit(order_id=other.pk)

        self.assertEqual(self.rpc.calls, [])
        self.assert_no_attempt()

    def test_missing_durable_journal_rejected(self):
        other = fixtures.MainnetPreparationJournalTests.order(
            self,
            identities=[fixtures.SECOND],
        )

        with self.assertRaises(PublicationPreparationError):
            self.submit(order_id=other.pk)

        self.assertEqual(self.rpc.calls, [])
        self.assert_no_attempt()

    def test_current_payment_mismatch_prevents_claim(self):
        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.submit(
                reverify_payment=lambda order:
                    fixtures.chain_proof(order, [fixtures.SECOND])
            )

        self.assertEqual(self.rpc.calls, [])
        self.assert_no_attempt()
        self.assert_state("prepared")

    def test_invalid_policy_prevents_any_rpc(self):
        with self.assertRaises(PublicationPreparationError):
            self.submit(max_fee_sats=0)

        self.assertEqual(self.rpc.calls, [])
        self.assert_no_attempt()

    def test_missing_reservation_prevents_claim(self):
        self.row().inputs.all().delete()

        with self.assertRaises(PublicationPreparationError):
            self.submit()

        self.assert_no_attempt()
        self.assertEqual(self.row().status, "prepared")

    def test_fresh_fee_policy_failure_prevents_claim(self):
        with self.assertRaises(PublicationPreparationError):
            self.submit(max_fee_sats=100)

        self.assert_no_attempt()
        self.assert_state("prepared")

    def test_existing_mempool_transaction_never_sent(self):
        self.rpc.mempool = {"vsize": 100}

        self.assertEqual(self.submit(), "submitted")

        self.assert_no_attempt()
        self.assert_state("submitted")

    def test_existing_confirmation_never_sent(self):
        self.rpc.confirmed()

        self.assertEqual(self.submit(), "confirmed")

        self.assert_no_attempt()
        self.assert_state("confirmed")

    def test_committed_claim_before_acknowledgment(self):
        self.assertEqual(self.submit(), "submitted")

        attempt = self.attempt()

        self.assertEqual(attempt.state, "accepted")
        self.assertIsNotNone(attempt.accepted_at)
        self.assertEqual(attempt.txid, self.rpc.txid)
        self.assertEqual(self.rpc.sends, ["abcd"])

        self.assertEqual(self.submit(), "submitted")
        self.assertEqual(self.rpc.sends, ["abcd"])

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects.count(), 1
        )

        self.assert_state("submitted")

    def test_interruption_after_acceptance_recovers_without_resend(self):
        self.rpc.mode = "after"

        with self.assertRaises(ConnectionError):
            self.submit()

        attempt = self.attempt()

        self.assertEqual(attempt.state, "claimed")
        self.assertIsNone(attempt.accepted_at)
        self.assert_state("prepared")

        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assertEqual(self.submit(), "submitted")
        self.assertEqual(self.rpc.sends, ["abcd"])

        self.rpc.confirmed()

        self.assertEqual(self.submit(), "confirmed")
        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assertEqual(self.attempt().pk, attempt.pk)

        self.assert_state("confirmed")

    def test_uncertain_failure_before_acceptance_never_retries(self):
        self.rpc.mode = "before"

        with self.assertRaises(BitcoinRPCError):
            self.submit()

        self.assertEqual(self.attempt().state, "claimed")
        self.assertIsNone(self.attempt().accepted_at)

        self.rpc.mode = "accepted"

        self.assertEqual(self.submit(), "prepared")
        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assert_state("prepared")

    def test_wrong_acknowledgment_retains_irreversible_claim(self):
        self.rpc.mode = "wrong"

        with self.assertRaises(PublicationPreparationError):
            self.submit()

        self.assertEqual(self.attempt().state, "claimed")

        self.rpc.mode = "accepted"

        self.assertEqual(self.submit(), "prepared")
        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assert_state("prepared")

    def test_payment_changes_after_claim_before_send(self):
        calls = []

        def payment(order):
            calls.append(order.pk)

            if len(calls) == 1:
                return fixtures.chain_proof(order)

            return fixtures.chain_proof(
                order, [fixtures.SECOND],
            )

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.submit(reverify_payment=payment)

        self.assertEqual(self.attempt().state, "claimed")
        self.assertEqual(self.rpc.sends, [])

        self.assertEqual(self.submit(), "prepared")
        self.assertEqual(self.rpc.sends, [])
        self.assert_state("prepared")

    def test_concurrent_workers_create_only_one_attempt_and_send(self):
        shared_sends = []

        order = self.order
        journal_id = self.journal_id

        helper = fixtures.MainnetPreparationJournalTests

        fakes = [
            helper.synthetic_rpc(self, order),
            helper.synthetic_rpc(self, order),
        ]

        rpcs = [
            SyntheticSubmissionRPC(
                fake, journal_id, shared_sends
            )
            for fake in fakes
        ]

        def worker(rpc):
            close_old_connections()

            try:
                return self.submit(rpc=rpc)

            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, rpcs))

        self.assertIn("submitted", results)

        self.assertTrue(
            all(
                status in {"prepared", "submitted"}
                for status in results
            )
        )

        self.assertEqual(shared_sends, ["abcd"])

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects.count(), 1
        )

        self.assert_state("submitted")

    def test_tampered_attempt_binding_rejected_before_rpc(self):
        self.rpc.mode = "before"

        with self.assertRaises(BitcoinRPCError):
            self.submit()

        BTCForeverSubmissionAttempt.objects.filter(
            publication_id=self.journal_id
        ).update(signed_sha256="0" * 64)

        self.rpc.calls.clear()

        with self.assertRaises(PublicationPreparationError):
            self.submit()

        self.assertEqual(self.rpc.calls, [])
        self.assertEqual(self.rpc.sends, ["abcd"])
        self.assert_state("prepared")
