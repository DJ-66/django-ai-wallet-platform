"""Automatic receipt refresh qualification using synthetic RPC only."""

import hashlib

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

from django.db import close_old_connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import tests_btc_forever_mainnet_release as release_fixtures
from . import tests_btc_forever_mainnet_journal as fixtures
from . import btc_forever_receipt_refresh as refresh_service

from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_wall import public_receipt

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **release_fixtures.FLAGS,
    "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED": True,
}


@override_settings(**FLAGS)
class AutomaticReceiptRefreshTests(TransactionTestCase):

    setUp = release_fixtures.MainnetPublicReleaseTests.setUp
    row = release_fixtures.MainnetPublicReleaseTests.row
    reservations = release_fixtures.MainnetPublicReleaseTests.reservations
    release = release_fixtures.MainnetPublicReleaseTests.release
    assert_state = release_fixtures.MainnetPublicReleaseTests.assert_state
    confirmed_release = (
        release_fixtures.MainnetPublicReleaseTests.confirmed_release
    )

    def batch(self, **overrides):
        options = {
            "rpc": self.rpc,
            "reverify_payment": fixtures.chain_proof,
            "expected_wallet": "synthetic-publisher",
        }

        options.update(overrides)

        return refresh_service.refresh_due_public_receipts(
            **options
        )

    def due(self, seconds=4000):
        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            verified_at=(
                timezone.now() - timedelta(seconds=seconds)
            ),
        )

        return self.row()

    def assert_result(self, results, expected):
        self.assertEqual(len(results), 1)

        self.assertEqual(
            results[0]["publication_id"],
            self.journal_id,
        )

        self.assertEqual(
            results[0]["result"],
            expected,
        )

        if expected == "failed":
            self.assertEqual(
                set(results[0]),
                {"publication_id", "result", "error"},
            )
        else:
            self.assertEqual(
                set(results[0]),
                {"publication_id", "result"},
            )

    def synthetic_invalid_target(self, txid, age):
        # Deliberately incomplete disposable receipt used to
        # verify batch ordering and per-publication isolation.
        order = BTCForeverOrder.objects.create(
            buyer=self.order.buyer,
            message="Synthetic invalid refresh fixture",
            binding_sha256="1" * 64,
            consented_at=timezone.now(),
            status="confirmed",
        )

        return BTCForeverPublication.objects.create(
            order=order,
            network="main",
            status="confirmed",
            visible=True,
            binding_sha256="1" * 64,
            message_sha256="2" * 64,
            txid=txid,
            signed_hex="abcd",
            op_return_vout=0,
            verified_at=(
                timezone.now() - timedelta(seconds=age)
            ),
        )

    @override_settings(
        BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False
    )
    def test_automatic_refresh_disabled_before_any_reader(self):
        self.confirmed_release()
        self.due()

        self.rpc.calls.clear()

        def forbidden(*args, **kwargs):
            self.fail("Disabled refresh contacted payment reader")

        with self.assertRaises(PublicationPreparationError):
            self.batch(reverify_payment=forbidden)

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", True)

        print("PASS: Automatic refresh disabled before any reader")

    def test_invalid_batch_policy_rejected_before_readers(self):
        self.confirmed_release()
        self.due()

        self.rpc.calls.clear()

        for options in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"limit": "20"},
            {"refresh_after_seconds": 0},
            {"refresh_after_seconds": 3601},
            {"refresh_after_seconds": True},
            {"expected_wallet": ""},
            {"reverify_payment": None},
        ):
            with self.subTest(options=options):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.batch(**options)

        with self.settings(
            BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS=0
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.batch()

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", True)

    def test_private_and_recent_receipts_not_selected(self):
        self.rpc.confirmed()

        # An independently confirmed transaction is still private
        # until an explicit release operation is authorized.
        self.assertEqual(self.batch(), [])
        self.assert_state("prepared", False)
        self.assertEqual(self.rpc.calls, [])

        self.confirmed_release()

        self.rpc.calls.clear()

        self.assertEqual(self.batch(), [])
        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", True)

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(visible=False)

        self.due()

        self.assertEqual(self.batch(), [])
        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", False)

        print("PASS: Automatic initial release and reactivation excluded")

    def test_due_refresh_preserves_durable_history(self):
        self.confirmed_release()

        row = self.due()

        self.assertIsNone(public_receipt(row.txid))

        attempt = BTCForeverSubmissionAttempt.objects.create(
            publication=row,
            txid=row.txid,
            binding_sha256=row.binding_sha256,
            signed_sha256=hashlib.sha256(
                bytes.fromhex(row.signed_hex)
            ).hexdigest(),
            state="claimed",
        )

        attempt_before = (
            BTCForeverSubmissionAttempt.objects
            .filter(pk=attempt.pk).values().get()
        )

        claims_before = list(
            self.order.payment_claims.order_by("pk").values()
        )

        reservations_before = self.reservations()
        verified_before = row.verified_at

        calls = []

        def payment(order):
            calls.append(order.pk)
            return fixtures.chain_proof(order)

        self.rpc.calls.clear()

        self.assert_result(
            self.batch(reverify_payment=payment),
            "refreshed",
        )

        renewed = self.assert_state("confirmed", True)

        self.assertGreater(
            renewed.verified_at,
            verified_before,
        )

        self.assertEqual(
            calls,
            [self.order.pk, self.order.pk],
        )

        self.assertIsNotNone(
            public_receipt(renewed.txid)
        )

        self.assertEqual(
            self.reservations(),
            reservations_before,
        )

        self.assertEqual(
            list(
                self.order.payment_claims
                .order_by("pk").values()
            ),
            claims_before,
        )

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects
            .filter(pk=attempt.pk).values().get(),
            attempt_before,
        )

        for method in (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "fundrawtransaction",
            "createrawtransaction",
        ):
            self.assertNotIn(method, self.rpc.calls)

        print("PASS: Due receipt independently refreshed")
        print("PASS: Durable payment and submission history unchanged")

    def test_payment_failure_revokes_existing_visibility(self):
        self.confirmed_release()
        self.due()
        self.rpc.calls.clear()

        self.assert_result(
            self.batch(
                reverify_payment=lambda order:
                    fixtures.chain_proof(
                        order, [fixtures.SECOND]
                    )
            ),
            "failed",
        )

        self.assertEqual(self.rpc.calls, [])

        row = self.assert_state("confirmed", False)

        self.assertIsNone(public_receipt(row.txid))

        # Restoring valid payment evidence does not authorize
        # automatic reactivation of a now-private publication.
        self.assertEqual(self.batch(), [])

        print("PASS: Automatic payment failure revokes visibility")

    def test_rpc_failure_revokes_existing_visibility(self):
        self.confirmed_release()
        self.due()

        before = self.row()

        self.rpc.wallet_error = -28

        self.assert_result(
            self.batch(),
            "failed",
        )

        row = self.assert_state("confirmed", False)

        self.assertEqual(row.block_hash, before.block_hash)
        self.assertEqual(row.verified_at, before.verified_at)
        self.assertIsNone(public_receipt(row.txid))

        print("PASS: Automatic RPC failure commits visibility revocation")

    def test_chain_displacement_revokes_without_reactivation(self):
        self.confirmed_release()
        self.due()

        self.rpc.wallet_tx = None
        self.rpc.active_block = "f" * 64

        self.assert_result(
            self.batch(),
            "revoked",
        )

        row = self.assert_state("reorg", False)

        self.assertIsNone(public_receipt(row.txid))

        self.rpc.confirmed(block="f" * 64)

        self.assertEqual(self.batch(), [])
        self.assert_state("reorg", False)

        print("PASS: Automatic reorganization revocation")
        print("PASS: Reconfirmation requires explicit public release")

    def test_increased_confirmation_policy_revokes_visibility(self):
        self.confirmed_release()
        self.due()

        with self.settings(
            BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS=4
        ):
            self.assert_result(
                self.batch(),
                "revoked",
            )

        row = self.assert_state("confirmed", False)

        self.assertIsNone(public_receipt(row.txid))

    def test_concurrent_revocation_after_selection_is_not_reversed(self):
        self.confirmed_release()
        self.due()

        self.rpc.calls.clear()

        selected = Event()
        proceed = Event()

        original = refresh_service.refresh_mainnet_public_release

        def pause_after_selection(**kwargs):
            selected.set()

            if not proceed.wait(timeout=10):
                raise TimeoutError("Synthetic synchronization failed")

            return original(**kwargs)

        def worker():
            close_old_connections()

            try:
                return self.batch()
            finally:
                close_old_connections()

        with patch.object(
            refresh_service,
            "refresh_mainnet_public_release",
            side_effect=pause_after_selection,
        ):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(worker)

                try:
                    self.assertTrue(
                        selected.wait(timeout=10)
                    )

                    with transaction.atomic():
                        BTCForeverPublication.objects.filter(
                            pk=self.journal_id
                        ).update(
                            visible=False,
                            updated_at=timezone.now(),
                        )
                finally:
                    proceed.set()

                results = future.result(timeout=15)

        self.assert_result(results, "skipped")

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", False)

        print("PASS: Concurrent revocation defeats stale refresh selection")

    def test_concurrently_renewed_receipt_skips_stale_selection(self):
        self.confirmed_release()
        self.due()

        self.rpc.calls.clear()

        original = refresh_service.refresh_mainnet_public_release

        def renew_after_selection(**kwargs):
            now = timezone.now()

            BTCForeverPublication.objects.filter(
                pk=self.journal_id
            ).update(
                verified_at=now,
                updated_at=now,
            )

            return original(**kwargs)

        with patch.object(
            refresh_service,
            "refresh_mainnet_public_release",
            side_effect=renew_after_selection,
        ):
            self.assert_result(
                self.batch(),
                "skipped",
            )

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", True)

        print("PASS: Stale receipt version cannot overwrite newer refresh")

    def test_batch_limit_order_and_failure_isolation(self):
        self.confirmed_release()
        self.due(seconds=2200)

        oldest = self.synthetic_invalid_target(
            "3" * 64,
            age=3000,
        )

        remaining = self.synthetic_invalid_target(
            "4" * 64,
            age=2000,
        )

        results = self.batch(limit=2)

        self.assertEqual(
            [
                (
                    item["publication_id"],
                    item["result"],
                )
                for item in results
            ],
            [
                (oldest.pk, "failed"),
                (self.journal_id, "refreshed"),
            ],
        )

        oldest.refresh_from_db()
        remaining.refresh_from_db()

        self.assertFalse(oldest.visible)
        self.assertTrue(remaining.visible)

        self.assert_state("confirmed", True)

        results = self.batch(limit=1)

        self.assertEqual(len(results), 1)

        self.assertEqual(
            results[0]["publication_id"],
            remaining.pk,
        )

        self.assertEqual(
            results[0]["result"],
            "failed",
        )

        remaining.refresh_from_db()

        self.assertFalse(remaining.visible)
        self.assert_state("confirmed", True)

        print("PASS: Deterministic bounded refresh selection")
        print("PASS: Failed receipt does not stop unrelated refresh")

    def test_null_and_future_receipt_timestamps_reverified(self):
        self.confirmed_release()

        # A future-dated receipt cannot be displayed until
        # fresh independent payment and chain verification.
        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            verified_at=(
                timezone.now() + timedelta(hours=1)
            )
        )

        self.assertIsNone(
            public_receipt(self.row().txid)
        )

        self.assert_result(
            self.batch(),
            "refreshed",
        )

        row = self.assert_state("confirmed", True)

        self.assertIsNotNone(row.verified_at)

        self.assertLessEqual(
            row.verified_at,
            timezone.now(),
        )

        self.assertIsNotNone(
            public_receipt(row.txid)
        )

        print("PASS: Future-dated receipt requires fresh verification")

        # A missing verification timestamp is different:
        # the existing journal invariant rejects malformed
        # confirmed history before any publication RPC.
        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(verified_at=None)

        self.assertIsNone(
            public_receipt(self.row().txid)
        )

        self.rpc.calls.clear()

        results = self.batch()

        self.assert_result(results, "failed")

        self.assertEqual(
            results[0]["error"],
            "PublicationPreparationError",
        )

        row = self.assert_state("confirmed", False)

        self.assertIsNone(row.verified_at)
        self.assertIsNone(public_receipt(row.txid))

        self.assertEqual(self.rpc.calls, [])

        # Malformed historical state requires explicit
        # operator review, not automatic rehabilitation.
        self.assertEqual(self.batch(), [])
        self.assert_state("confirmed", False)

        print("PASS: Missing confirmation timestamp fails closed")
        print("PASS: Invalid historical receipt never automatically reactivated")

    def test_batch_rejects_outer_database_transaction(self):
        self.confirmed_release()
        self.due()
        self.rpc.calls.clear()

        with transaction.atomic():
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.batch()

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("confirmed", True)

        print("PASS: Batch requires independent durable transactions")

    def test_regtest_and_nonconfirmed_publications_excluded(self):
        self.confirmed_release()
        self.due()

        self.rpc.calls.clear()

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(network="regtest")

        self.assertEqual(self.batch(), [])

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            network="main",
            status="submitted",
        )

        self.assertEqual(self.batch(), [])
        self.assertEqual(self.rpc.calls, [])

        self.assertIsNone(
            public_receipt(self.row().txid)
        )

        print("PASS: Regtest and nonconfirmed receipts excluded")
