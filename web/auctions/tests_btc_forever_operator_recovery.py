"""Private operator diagnostics in disposable PostgreSQL only."""

import hashlib
import json

from datetime import timedelta
from unittest.mock import patch

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import tests_btc_forever_mainnet_release as release_fixtures
from . import btc_forever_operator_recovery as recovery

from .btc_forever_publication_prepare import PublicationPreparationError

from .models import (
    BTCForeverOrder,
    BTCForeverPaymentClaim,
    BTCForeverPublication,
    BTCForeverPublicationInput,
    BTCForeverSubmissionAttempt,
    PaymentIntent,
)


FLAGS = {
    **release_fixtures.FLAGS,
    "BTC_FOREVER_OPERATOR_RECOVERY_ENABLED": True,
}


@override_settings(**FLAGS)
class MainnetOperatorRecoveryTests(TransactionTestCase):

    setUp = release_fixtures.MainnetPublicReleaseTests.setUp
    row = release_fixtures.MainnetPublicReleaseTests.row
    reservations = release_fixtures.MainnetPublicReleaseTests.reservations
    release = release_fixtures.MainnetPublicReleaseTests.release
    assert_state = release_fixtures.MainnetPublicReleaseTests.assert_state
    confirmed_release = (
        release_fixtures.MainnetPublicReleaseTests.confirmed_release
    )

    def inspect(self, **kwargs):
        return recovery.inspect_mainnet_publications(**kwargs)

    def item(self):
        self.rpc.calls.clear()

        result = self.inspect()

        self.assertEqual(len(result["items"]), 1)
        self.assertIsNone(result["next_after_id"])

        item = result["items"][0]

        self.assertEqual(
            item["publication_id"],
            self.journal_id,
        )

        for name in (
            "live_chain_verified",
            "exact_input_binding_verified",
            "transaction_absence_established",
            "submission_authorized",
            "reservation_release_authorized",
        ):
            self.assertIs(item[name], False)

        self.assertEqual(self.rpc.calls, [])

        return item

    def create_attempt(self, state="claimed", **overrides):
        row = self.row()

        options = {
            "publication": row,
            "txid": row.txid,
            "binding_sha256": row.binding_sha256,
            "signed_sha256": hashlib.sha256(
                bytes.fromhex(row.signed_hex)
            ).hexdigest(),
            "state": state,
        }

        options.update(overrides)

        attempt = BTCForeverSubmissionAttempt.objects.create(
            **options
        ) if state == "claimed" else (
            BTCForeverSubmissionAttempt.objects.create(
                **{
                    **options,
                    "accepted_at": (
                        timezone.now() + timedelta(seconds=1)
                    ),
                }
            )
        )

        return attempt

    def set_status(self, status):
        BTCForeverOrder.objects.filter(
            pk=self.order.pk
        ).update(status=status)

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(status=status)

    def snapshot(self):
        tables = (
            BTCForeverOrder,
            BTCForeverPaymentClaim,
            BTCForeverPublication,
            BTCForeverPublicationInput,
            BTCForeverSubmissionAttempt,
            PaymentIntent,
        )

        return {
            model.__name__: list(
                model.objects.order_by("pk").values()
            )
            for model in tables
        }

    def extra_publication(self, txid, network="main"):
        order = BTCForeverOrder.objects.create(
            buyer=self.order.buyer,
            message="Disposable diagnostics fixture",
            binding_sha256="1" * 64,
            consented_at=timezone.now(),
            status="prepared",
        )

        return BTCForeverPublication.objects.create(
            order=order,
            network=network,
            binding_sha256="1" * 64,
            message_sha256="2" * 64,
            txid=txid,
            signed_hex="abcd",
            status="prepared",
            fee_sats=200,
            op_return_vout=0,
        )

    @override_settings(
        BTC_FOREVER_OPERATOR_RECOVERY_ENABLED=False
    )
    def test_diagnostics_disabled_before_database_access(self):
        with CaptureQueriesContext(connection) as queries:
            with self.assertRaises(PublicationPreparationError):
                self.inspect()

        self.assertEqual(len(queries), 0)

        print("PASS: Operator diagnostics disabled before database access")

    def test_invalid_limits_and_cursors_rejected(self):
        with CaptureQueriesContext(connection) as queries:
            for options in (
                {"limit": 0},
                {"limit": 101},
                {"limit": True},
                {"limit": "20"},
                {"after_id": -1},
                {"after_id": True},
                {"after_id": "1"},
            ):
                with self.subTest(options=options):
                    with self.assertRaises(
                        PublicationPreparationError
                    ):
                        self.inspect(**options)

        self.assertEqual(len(queries), 0)

    def test_prepared_without_attempt_does_not_authorize_submission(self):
        item = self.item()

        self.assertEqual(
            item["classification"],
            "prepared_without_attempt",
        )

        self.assertEqual(
            item["stored_chain_state"],
            "no_stored_observation",
        )

        self.assertEqual(item["attempt_state"], "none")
        self.assertEqual(item["integrity_issues"], [])

        print("PASS: Prepared journal is not a submission authorization")

    def test_stranded_claim_requires_manual_review(self):
        self.create_attempt()

        before = self.snapshot()

        item = self.item()

        self.assertEqual(
            item["classification"],
            "unresolved_submission_claim",
        )

        self.assertTrue(item["manual_review_required"])
        self.assertEqual(item["attempt_state"], "claimed")
        self.assertEqual(self.snapshot(), before)

        print("PASS: Unresolved irreversible claim requires manual review")
        print("PASS: No transaction absence or retry inferred")

    def test_accepted_prepared_journal_reported_inconsistent(self):
        self.create_attempt(state="accepted")

        item = self.item()

        self.assertIn(
            "accepted_attempt_with_prepared_journal",
            item["integrity_issues"],
        )

        self.assertTrue(item["manual_review_required"])

    def test_acknowledged_submission_distinguished_from_confirmation(self):
        self.create_attempt(state="accepted")
        self.set_status("submitted")

        item = self.item()

        self.assertEqual(
            item["classification"],
            "acknowledged_submission",
        )

        self.assertEqual(
            item["stored_chain_state"],
            "stored_submission_observation",
        )

        self.assertEqual(item["attempt_state"], "accepted")
        self.assertEqual(item["receipt_state"], "not_confirmed")

        print("PASS: Acknowledgment distinguished from confirmation")

    def test_unacknowledged_observed_confirmation_preserves_claim(self):
        self.create_attempt()
        self.confirmed_release()

        before = self.snapshot()

        item = self.item()

        self.assertEqual(
            item["classification"],
            "unacknowledged_stored_observation",
        )

        self.assertEqual(
            item["stored_chain_state"],
            "stored_confirmation",
        )

        self.assertEqual(item["attempt_state"], "claimed")
        self.assertTrue(item["manual_review_required"])
        self.assertEqual(item["integrity_issues"], [])

        self.assertEqual(self.snapshot(), before)

        print("PASS: Unacknowledged independently observed transaction distinguished")

    def test_private_stale_missing_and_future_confirmation_states(self):
        self.confirmed_release()

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(visible=False)

        item = self.item()

        self.assertFalse(item["visibility_flag"])
        self.assertEqual(item["receipt_state"], "fresh_stored")

        for timestamp, expected in (
            (
                timezone.now() - timedelta(hours=2),
                "stale",
            ),
            (None, "missing_timestamp"),
            (
                timezone.now() + timedelta(hours=1),
                "future_timestamp",
            ),
        ):
            with self.subTest(expected=expected):
                BTCForeverPublication.objects.filter(
                    pk=self.journal_id
                ).update(verified_at=timestamp)

                item = self.item()

                self.assertEqual(
                    item["receipt_state"],
                    expected,
                )

                self.assertTrue(
                    item["manual_review_required"]
                )

                self.assertFalse(item["visibility_flag"])

        print("PASS: Private and invalid receipt ages diagnosed without writes")

    def test_reorganization_state_requires_manual_review(self):
        self.confirmed_release()

        self.rpc.wallet_tx = None
        self.rpc.active_block = "f" * 64

        self.assertFalse(self.release())

        item = self.item()

        self.assertEqual(
            item["stored_chain_state"],
            "stored_reorganization",
        )

        self.assertTrue(item["manual_review_required"])
        self.assertFalse(item["visibility_flag"])

    def test_tampered_attempt_binding_reported_without_repair(self):
        self.create_attempt(
            signed_sha256="0" * 64,
        )

        before = self.snapshot()

        item = self.item()

        self.assertIn(
            "submission_attempt_binding_mismatch",
            item["integrity_issues"],
        )

        self.assertTrue(item["manual_review_required"])
        self.assertEqual(self.snapshot(), before)

        print("PASS: Tampered attempt detected without modifying claim")

    def test_missing_and_malformed_reservations_reported(self):
        self.row().inputs.update(network="regtest")

        item = self.item()

        self.assertIn(
            "invalid_input_reservation_structure",
            item["integrity_issues"],
        )

        # Delete only intentionally malformed disposable test data.
        self.row().inputs.all().delete()

        item = self.item()

        self.assertIn(
            "missing_input_reservations",
            item["integrity_issues"],
        )

        self.assertEqual(item["reservation_count"], 0)
        self.assertTrue(item["manual_review_required"])

        print("PASS: Missing reservation diagnosed without authorizing replacement")

    def test_journal_and_authorization_mismatch_reported(self):
        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            binding_sha256="0" * 64,
            message_sha256="0" * 64,
        )

        # Intentional synthetic authorization corruption.
        self.order.payment_claims.all().delete()

        item = self.item()

        self.assertIn(
            "publication_journal_binding_mismatch",
            item["integrity_issues"],
        )

        self.assertIn(
            "publication_message_binding_mismatch",
            item["integrity_issues"],
        )

        self.assertIn(
            "durable_payment_authorization_invalid",
            item["integrity_issues"],
        )

        self.assertTrue(item["manual_review_required"])

    def test_bounded_cursor_pagination_excludes_regtest(self):
        extra = self.extra_publication("3" * 64)
        self.extra_publication("4" * 64, network="regtest")

        first = self.inspect(limit=1)

        self.assertEqual(
            [item["publication_id"] for item in first["items"]],
            [self.journal_id],
        )

        self.assertEqual(
            first["next_after_id"],
            self.journal_id,
        )

        second = self.inspect(
            limit=1,
            after_id=first["next_after_id"],
        )

        self.assertEqual(
            [item["publication_id"] for item in second["items"]],
            [extra.pk],
        )

        self.assertIsNone(second["next_after_id"])

        self.assertEqual(
            self.inspect(after_id=extra.pk),
            {
                "items": [],
                "next_after_id": None,
            },
        )

        print("PASS: Bounded deterministic mainnet-only diagnostic pagination")

    def test_postgresql_enforces_read_only_repeatable_snapshot(self):
        self.create_attempt()

        before = self.snapshot()

        original = recovery._describe
        modes = []

        def inspect_transaction(row, now, policy):
            with connection.cursor() as cursor:
                cursor.execute("SHOW transaction_read_only")
                read_only = cursor.fetchone()[0]

                cursor.execute("SHOW transaction_isolation")
                isolation = cursor.fetchone()[0]

            modes.append((read_only, isolation))

            return original(row, now, policy)

        with patch.object(
            recovery,
            "_describe",
            side_effect=inspect_transaction,
        ):
            self.item()

        self.assertEqual(
            modes,
            [("on", "repeatable read")],
        )

        self.assertEqual(self.snapshot(), before)

        print("PASS: PostgreSQL enforces read-only repeatable snapshot")
        print("PASS: All financial and publication records unchanged")

    def test_diagnostic_output_excludes_private_payloads(self):
        self.create_attempt()

        row = self.row()
        item = self.item()

        self.assertEqual(
            set(item),
            {
                "publication_id",
                "journal_status",
                "attempt_state",
                "classification",
                "stored_chain_state",
                "receipt_state",
                "visibility_flag",
                "reservation_count",
                "integrity_issues",
                "manual_review_required",
                "live_chain_verified",
                "exact_input_binding_verified",
                "transaction_absence_established",
                "submission_authorized",
                "reservation_release_authorized",
            },
        )

        encoded = json.dumps(item)

        for private in (
            row.signed_hex,
            row.txid,
            row.binding_sha256,
            self.order.message,
            str(self.order.pk),
        ):
            self.assertNotIn(private, encoded)

        print("PASS: Diagnostic output excludes private transaction and customer data")

    def test_outer_transaction_rejected(self):
        before = self.snapshot()

        with transaction.atomic():
            with self.assertRaises(PublicationPreparationError):
                self.inspect()

        self.assertEqual(self.snapshot(), before)

        print("PASS: Operator diagnostics require independent read-only transaction")
