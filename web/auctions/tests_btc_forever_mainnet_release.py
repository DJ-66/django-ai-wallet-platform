"""Synthetic Bitcoin responses and disposable PostgreSQL only."""

import hashlib

from datetime import timedelta

from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import tests_btc_forever_mainnet_journal as fixtures
from . import tests_btc_forever_mainnet_observation as observations

from .btc_forever_mainnet_release import (
    refresh_mainnet_public_release,
)

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_services import BTCForeverError

from .btc_forever_wall import (
    eligible_publications,
    public_receipt,
)

from .models import (
    BTCForeverPublication,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **observations.FLAGS,
    "BTC_FOREVER_WALL_ENABLED": True,
    "BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED": True,
    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED": False,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": False,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
    "BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS": 3,
    "BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS": 3600,
}


@override_settings(**FLAGS)
class MainnetPublicReleaseTests(TransactionTestCase):

    def setUp(self):
        helper = fixtures.MainnetPreparationJournalTests

        self.order = helper.order(self)
        self.fake = helper.synthetic_rpc(self, self.order)

        self.journal_id = helper.prepare(
            self,
            self.order,
            self.fake,
        )

        self.rpc = observations.SyntheticObservationRPC(
            self.fake
        )

        self.reserved = self.reservations()

    def row(self):
        return BTCForeverPublication.objects.get(
            pk=self.journal_id
        )

    def reservations(self):
        return list(
            self.row().inputs.values_list(
                "pk",
                "network",
                "previous_txid",
                "previous_vout",
            )
        )

    def release(self, **overrides):
        options = {
            "order_id": self.order.pk,
            "rpc": self.rpc,
            "reverify_payment": fixtures.chain_proof,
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

        self.assertEqual(row.txid, self.rpc.txid)
        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(self.reservations(), self.reserved)

        return row

    def confirmed_release(self):
        self.rpc.confirmed()

        self.assertTrue(self.release())

        self.assert_state("confirmed", True)

    @override_settings(
        BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED=False
    )
    def test_disabled_before_any_rpc(self):
        with self.assertRaises(PublicationPreparationError):
            self.release()

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("prepared", False)

    def test_unknown_and_mempool_transactions_remain_private(self):
        self.assertFalse(self.release())
        self.assert_state("prepared", False)

        self.rpc.mempool = {"vsize": 100}

        self.assertFalse(self.release())
        self.assert_state("submitted", False)

        self.assertIsNone(public_receipt(self.rpc.txid))

    def test_verified_confirmation_permits_explicit_release(self):
        calls = []

        def payment(order):
            calls.append(order.pk)
            return fixtures.chain_proof(order)

        self.rpc.confirmed()

        self.assertTrue(
            self.release(reverify_payment=payment)
        )

        self.assertEqual(
            calls,
            [self.order.pk, self.order.pk],
        )

        row = self.assert_state("confirmed", True)

        self.assertEqual(row.confirmations, 3)
        self.assertEqual(row.block_hash, self.rpc.block)
        self.assertIsNotNone(row.verified_at)

        self.assertIn("getblock", self.rpc.calls)
        self.assertIn("getrawtransaction", self.rpc.calls)

        before = list(self.rpc.calls)

        receipt = public_receipt(row.txid)

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["txid"], row.txid)

        self.assertNotIn("signed_hex", receipt)
        self.assertNotIn("order_id", receipt)
        self.assertNotIn("payment_intent_id", receipt)

        self.assertEqual(self.rpc.calls, before)

    def test_initial_insufficient_confirmation_remains_private(self):
        self.rpc.confirmations = 2
        self.rpc.confirmed()

        self.assertFalse(self.release())

        row = self.assert_state("confirmed", False)

        self.assertEqual(row.confirmations, 2)
        self.assertIsNone(public_receipt(row.txid))

    def test_confirmation_policy_increase_revokes_visibility(self):
        self.confirmed_release()

        with self.settings(
            BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS=4
        ):
            self.assertIsNone(
                public_receipt(self.rpc.txid)
            )

            self.assertFalse(
                self.release(min_confirmations=4)
            )

        self.assert_state("confirmed", False)

    def test_reorganization_revokes_and_reconfirmation_recovers(self):
        self.confirmed_release()

        self.rpc.wallet_tx = None
        self.rpc.active_block = "f" * 64

        self.assertFalse(self.release())
        self.assert_state("reorg", False)

        self.assertIsNone(public_receipt(self.rpc.txid))

        self.rpc.confirmed(block="f" * 64)

        self.assertTrue(self.release())

        row = self.assert_state("confirmed", True)

        self.assertEqual(row.block_hash, "f" * 64)

    def test_rpc_failure_commits_visibility_revocation(self):
        self.confirmed_release()

        before = self.row()

        self.rpc.wallet_error = -28

        with self.assertRaises(BitcoinRPCError):
            self.release()

        row = self.assert_state("confirmed", False)

        self.assertEqual(row.block_hash, before.block_hash)
        self.assertEqual(row.verified_at, before.verified_at)
        self.assertEqual(row.confirmations, before.confirmations)

        self.assertIsNone(public_receipt(self.rpc.txid))

    def test_fresh_payment_mismatch_revokes_before_rpc(self):
        self.confirmed_release()

        self.rpc.calls.clear()

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.release(
                reverify_payment=lambda order:
                    fixtures.chain_proof(
                        order, [fixtures.SECOND]
                    )
            )

        self.assertEqual(self.rpc.calls, [])

        self.assert_state("confirmed", False)
        self.assertIsNone(public_receipt(self.rpc.txid))

    def test_final_payment_reverification_failure_revokes(self):
        self.confirmed_release()

        calls = []

        def payment(order):
            calls.append(order.pk)

            if len(calls) == 1:
                return fixtures.chain_proof(order)

            return fixtures.chain_proof(
                order, [fixtures.SECOND]
            )

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.release(reverify_payment=payment)

        self.assertEqual(len(calls), 2)
        self.assert_state("confirmed", False)

    def test_invalid_durable_authorization_remains_hidden(self):
        self.confirmed_release()

        self.order.payment_claims.all().delete()
        self.rpc.calls.clear()

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.release()

        self.assertEqual(self.rpc.calls, [])

        self.assert_state("confirmed", False)
        self.assertIsNone(public_receipt(self.rpc.txid))

    def test_missing_reservation_revokes_existing_visibility(self):
        self.confirmed_release()

        self.row().inputs.all().delete()

        with self.assertRaises(PublicationPreparationError):
            self.release()

        row = self.row()

        self.assertEqual(row.status, "confirmed")
        self.assertFalse(row.visible)
        self.assertIsNone(public_receipt(row.txid))

    def test_regtest_journal_never_released(self):
        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(network="regtest")

        with self.assertRaises(PublicationPreparationError):
            self.release()

        self.assertEqual(self.rpc.calls, [])
        self.assertFalse(self.row().visible)

    def test_stale_and_future_receipts_hidden_without_rpc(self):
        self.confirmed_release()

        before = list(self.rpc.calls)

        for delta in (
            timedelta(hours=-2),
            timedelta(hours=1),
        ):
            BTCForeverPublication.objects.filter(
                pk=self.journal_id
            ).update(
                verified_at=timezone.now() + delta
            )

            self.assertIsNone(
                public_receipt(self.rpc.txid)
            )

            self.assertFalse(
                eligible_publications().filter(
                    txid=self.rpc.txid
                ).exists()
            )

        self.assertEqual(self.rpc.calls, before)

        self.assertTrue(self.release())
        self.assertIsNotNone(public_receipt(self.rpc.txid))

    def test_invalid_public_policy_fails_closed(self):
        self.confirmed_release()

        before = list(self.rpc.calls)

        with self.settings(
            BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS=0
        ):
            self.assertIsNone(
                public_receipt(self.rpc.txid)
            )

            self.assertFalse(
                eligible_publications().exists()
            )

            with self.assertRaises(PublicationPreparationError):
                self.release()

        self.assertEqual(self.rpc.calls, before)

    def test_existing_submission_attempt_preserved(self):
        row = self.row()

        attempt = BTCForeverSubmissionAttempt.objects.create(
            publication=row,
            txid=row.txid,
            binding_sha256=row.binding_sha256,
            signed_sha256=hashlib.sha256(
                bytes.fromhex(row.signed_hex)
            ).hexdigest(),
            state="claimed",
        )

        before = (
            attempt.pk,
            attempt.state,
            attempt.claimed_at,
            attempt.accepted_at,
            attempt.signed_sha256,
        )

        self.confirmed_release()

        self.rpc.wallet_tx = None
        self.rpc.active_block = "f" * 64

        self.assertFalse(self.release())

        attempt.refresh_from_db()

        self.assertEqual(
            (
                attempt.pk,
                attempt.state,
                attempt.claimed_at,
                attempt.accepted_at,
                attempt.signed_sha256,
            ),
            before,
        )

        self.assert_state("reorg", False)

    def test_chain_tip_change_revokes_existing_visibility(self):
        self.confirmed_release()

        self.fake.chain_checks = 0
        self.fake.tip_after = "f" * 64

        with self.assertRaises(PublicationPreparationError):
            self.release()

        self.assert_state("confirmed", False)
        self.assertIsNone(public_receipt(self.rpc.txid))


@override_settings(**FLAGS)
class MainnetCustomerPublicReleaseTests(TransactionTestCase):

    def test_customer_publication_confirmation_and_reorg(self):
        from .btc_forever_authorization import assert_authorized

        helper = fixtures.MainnetPreparationJournalTests

        order = helper.order(self)

        order.reviewer = None
        order.reviewed_at = None
        order.approved_binding_sha256 = ""
        order.customer_authorized_at = order.consented_at
        order.customer_authorized_binding_sha256 = (
            order.binding_sha256
        )

        order.save(update_fields=[
            "reviewer",
            "reviewed_at",
            "approved_binding_sha256",
            "customer_authorized_at",
            "customer_authorized_binding_sha256",
        ])

        assert_authorized(order)

        self.assertEqual(order.status, "paid")
        self.assertIsNone(order.reviewer_id)

        fake = helper.synthetic_rpc(self, order)

        journal_id = helper.prepare(
            self,
            order,
            fake,
        )

        publication = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        self.assertEqual(publication.status, "prepared")
        self.assertFalse(publication.visible)

        self.assertIsNone(
            public_receipt(publication.txid)
        )

        rpc = observations.SyntheticObservationRPC(fake)

        def release():
            return refresh_mainnet_public_release(
                order_id=order.pk,
                rpc=rpc,
                reverify_payment=fixtures.chain_proof,
                expected_wallet="synthetic-publisher",
                min_confirmations=3,
            )

        # Unknown and mempool-only transactions must not
        # become public receipts.
        self.assertFalse(release())

        rpc.mempool = {"vsize": 100}

        self.assertFalse(release())

        self.assertIsNone(
            public_receipt(publication.txid)
        )

        # Synthetic independently confirmed transaction.
        rpc.confirmed()

        self.assertTrue(release())

        publication.refresh_from_db()
        order.refresh_from_db()

        self.assertEqual(order.status, "confirmed")
        self.assertEqual(publication.status, "confirmed")
        self.assertTrue(publication.visible)

        calls_before = list(rpc.calls)

        receipt = public_receipt(publication.txid)

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["message"], order.message)
        self.assertEqual(receipt["txid"], publication.txid)

        for private in (
            "signed_hex",
            "order_id",
            "buyer_id",
            "payment_intent_id",
            "customer_authorized_binding_sha256",
        ):
            self.assertNotIn(private, receipt)

        self.assertEqual(rpc.calls, calls_before)

        # Synthetic chain reorganization revokes visibility.
        rpc.wallet_tx = None
        rpc.active_block = "f" * 64

        self.assertFalse(release())

        publication.refresh_from_db()
        order.refresh_from_db()

        self.assertEqual(order.status, "reorg")
        self.assertFalse(publication.visible)

        self.assertIsNone(
            public_receipt(publication.txid)
        )

        # Reconfirmation restores the existing receipt,
        # without replacing the publication transaction.
        rpc.confirmed(block="f" * 64)

        self.assertTrue(release())

        publication.refresh_from_db()

        self.assertTrue(publication.visible)
        self.assertEqual(publication.block_hash, "f" * 64)

        self.assertIsNotNone(
            public_receipt(publication.txid)
        )

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order=order
            ).count(),
            1,
        )
