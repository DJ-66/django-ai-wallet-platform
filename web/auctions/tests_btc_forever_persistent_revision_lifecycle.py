"""Actual persistent revision and signed pinned TLS lifecycle.

All revision records, signing authorities, TLS servers and payments
are disposable synthetic qualification fixtures.
"""

import hashlib
import os
import shutil
import tempfile

from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

from django.test import TransactionTestCase, override_settings

from . import btc_forever_trusted_revision as revision

from . import (
    tests_btc_forever_signed_pinned_tls_lifecycle as signed_lifecycle,
)


FLAGS = {
    **signed_lifecycle.FLAGS,
    "BTC_FOREVER_TRUSTED_REVISION_ENABLED": True,
}


@override_settings(**FLAGS)
class PersistentRevisionLifecycleTests(TransactionTestCase):

    for helper in (
        "initialize",
        "snapshot",
        "btcpay_fixture",
        "sui_fixture",
        "prepare",
        "row",
        "submit",
        "release",
        "attempt",
        "attempt_binding",
        "payment",
        "assert_state",
        "assert_payment_preserved",
        "assert_no_server_errors",
        "rpc_response",
        "provider_response",
        "sui_response",
        "routes",
        "payment_routes",
        "clear_records",
        "assert_wire_boundaries",
        "assert_durable_history",
        "ready_visible_receipt",
        "assert_successful_refresh",
        "assert_failed_refresh",
        "create_runtime",
        "connections",
        "assert_private_after_recovery",
        "certificate_failure",
        "stop_server",
        "start_pinned_server",
        "setup_wire_payment",
        "assert_pinned_authorities",
        "create_signed_approval",
        "transport",
        "rebuild_signed_runtime",
        "assert_signed_refresh",
        "assert_no_connection_refresh_failure",
    ):
        locals()[helper] = getattr(
            signed_lifecycle.SignedPinnedTLSLifecycleTests,
            helper,
        )

    del helper

    def setUp(self):
        signed_lifecycle.SignedPinnedTLSLifecycleTests.setUp(self)

        self.revision_directory = tempfile.TemporaryDirectory(
            prefix="fanz-persistent-revision-lifecycle-"
        )

        self.addCleanup(self.revision_directory.cleanup)

        self.revision_path = (
            Path(self.revision_directory.name).resolve()
            / "trusted-revision.sqlite3"
        )

        self.revision_key = Ed25519PrivateKey.generate()

        self.revision_public_key = (
            self.revision_key.public_key().public_bytes(
                Encoding.Raw,
                PublicFormat.Raw,
            )
        )

        self.assertNotEqual(
            self.revision_public_key,
            self.approval_public_key,
        )

        self.minimum_revision = 7
        self.floor_available = True
        self.floor_reads = 0

        self.revision_store = self.open_revision_store()

        initial = self.sign_transition(
            target=7,
            previous=0,
            digest=revision.ZERO_DIGEST,
        )

        self.assertEqual(
            self.revision_store.initialize(**initial),
            7,
        )

        self.assertEqual(
            self.revision_store.read_revision(),
            7,
        )

    def read_minimum_revision(self):
        self.floor_reads += 1

        if not self.floor_available:
            raise RuntimeError(
                "Synthetic independent revision floor unavailable"
            )

        return self.minimum_revision

    def open_revision_store(self):
        return revision.TrustedApprovalRevisionStore(
            path=self.revision_path,
            trusted_public_key=self.revision_public_key,
            minimum_revision_reader=self.read_minimum_revision,
        )

    def sign_transition(self, *, target, previous, digest):
        document = revision.canonical_transition_bytes({
            "schema": 1,
            "purpose": revision.PURPOSE,
            "scope": revision.SCOPE,
            "revision": target,
            "previous_revision": previous,
            "previous_digest": digest,
        })

        return {
            "document": document,
            "signature": self.revision_key.sign(document),
        }

    def read_trusted_revision(self):
        self.revision_reads += 1

        return self.revision_store.read_revision()

    def advance_revision(self):
        current, digest = self.revision_store.read_head()

        transition = self.sign_transition(
            target=current + 1,
            previous=current,
            digest=digest,
        )

        advanced = self.revision_store.advance(**transition)

        self.assertEqual(advanced, current + 1)

        self.minimum_revision = advanced
        self.trusted_revision = advanced

        self.revision_store = self.open_revision_store()

        self.assertEqual(
            self.revision_store.read_revision(),
            advanced,
        )

        return advanced

    def revision_fingerprint(self):
        return hashlib.sha256(
            self.revision_path.read_bytes()
        ).hexdigest()

    def assert_persistent_signed_refresh(self, rail):
        before = self.revision_fingerprint()

        self.assert_signed_refresh(rail)

        self.assertEqual(
            self.revision_fingerprint(),
            before,
        )

        self.assertEqual(
            self.revision_store.read_revision(),
            7,
        )

        self.assertGreater(self.revision_reads, 0)
        self.assertGreater(self.floor_reads, 0)

    def test_btc_lifecycle_uses_persistent_trusted_revision(self):
        self.assert_persistent_signed_refresh("btc")

        print(
            "PASS: BTC signed TLS lifecycle uses persistent trusted revision without journal writes"
        )

    def test_doge_lifecycle_uses_persistent_trusted_revision(self):
        self.assert_persistent_signed_refresh("doge")

        print(
            "PASS: DOGE signed TLS lifecycle uses persistent trusted revision without journal writes"
        )

    def test_sui_lifecycle_uses_persistent_trusted_revision(self):
        self.assert_persistent_signed_refresh("sui")

        print(
            "PASS: SUI signed TLS lifecycle uses persistent trusted revision without journal writes"
        )

    def test_committed_revision_advancement_revokes_existing_receipt(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        self.assertEqual(self.advance_revision(), 8)

        committed = self.revision_fingerprint()

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.assertEqual(
            self.revision_fingerprint(),
            committed,
        )

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(attempt_before)

        print(
            "PASS: Durable revision advancement revokes existing receipt before network access"
        )

        print(
            "PASS: New signed approval cannot automatically reactivate receipt after persistent revocation"
        )

    def test_corrupt_revision_state_revokes_without_repair(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        self.revision_path.write_bytes(
            b"synthetic-corrupt-revision-journal"
        )

        corrupted = self.revision_fingerprint()

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.assertEqual(
            self.revision_fingerprint(),
            corrupted,
        )

        self.assert_durable_history(attempt_before)

        print(
            "PASS: Corrupt trusted revision state revokes receipt without network access or automatic repair"
        )

    def test_missing_revision_state_revokes_without_reinitialization(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()
        original = self.revision_fingerprint()

        preserved = self.revision_path.with_name(
            "preserved-revision.sqlite3"
        )

        os.rename(self.revision_path, preserved)

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.assertFalse(self.revision_path.exists())

        self.assertEqual(
            hashlib.sha256(
                preserved.read_bytes()
            ).hexdigest(),
            original,
        )

        os.rename(preserved, self.revision_path)

        self.revision_store = self.open_revision_store()

        self.assert_private_after_recovery(attempt_before)

        print(
            "PASS: Missing trusted revision journal fails closed without implicit initialization"
        )

    def test_restored_older_journal_rejected_by_independent_floor(self):
        attempt_before = self.ready_visible_receipt("btc")

        older = self.revision_path.with_name(
            "older-signed-journal.sqlite3"
        )

        newer = self.revision_path.with_name(
            "newer-signed-journal.sqlite3"
        )

        shutil.copy2(self.revision_path, older)

        self.assertEqual(self.advance_revision(), 8)

        shutil.copy2(self.revision_path, newer)

        # Only the disposable synthetic journal is restored.
        # Its independent minimum revision remains at revision 8.
        shutil.copy2(older, self.revision_path)

        self.revision_store = self.open_revision_store()

        restored = self.revision_fingerprint()
        before = self.connections()

        self.assertEqual(self.minimum_revision, 8)

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.assertEqual(
            self.revision_fingerprint(),
            restored,
        )

        shutil.copy2(newer, self.revision_path)

        self.revision_store = self.open_revision_store()

        self.assertEqual(
            self.revision_store.read_revision(),
            8,
        )

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(attempt_before)

        print(
            "PASS: Restored older signed journal cannot authorize TLS below independent higher floor"
        )

    def test_revision_advanced_during_actual_tls_response(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        server = self.servers["btcpay"]

        original_responder = server.responder

        def advance_during_response(request):
            response = original_responder(request)

            self.advance_revision()

            return response

        server.responder = advance_during_response

        try:
            self.assert_failed_refresh(
                attempt_before,
                expected_error="ReadOnlyRuntimeError",
            )

        finally:
            server.responder = original_responder

        after = self.connections()

        self.assertEqual(
            self.revision_store.read_revision(),
            8,
        )

        self.assertEqual(
            after["btcpay"],
            before["btcpay"] + 1,
        )

        self.assertEqual(len(server.records), 1)

        for role in before:
            if role != "btcpay":
                self.assertEqual(after[role], before[role])

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(attempt_before)

        self.assert_pinned_authorities()

        print(
            "PASS: Committed revision advancement during actual TLS response prevents response acceptance"
        )

        print(
            "PASS: Persistent revision revocation never retries or selects an alternate destination"
        )

    def test_trusted_revision_emergency_disable_revokes_without_network(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()
        original = self.revision_fingerprint()
        floor_reads_before = self.floor_reads

        with self.settings(
            BTC_FOREVER_TRUSTED_REVISION_ENABLED=False,
        ):
            self.assert_no_connection_refresh_failure(
                attempt_before,
                before,
            )

        self.assertEqual(
            self.floor_reads,
            floor_reads_before,
        )

        self.assertEqual(
            self.revision_fingerprint(),
            original,
        )

        self.assert_private_after_recovery(attempt_before)

        print(
            "PASS: Persistent revision emergency disable revokes without floor access or network connection"
        )

    def test_independent_floor_failure_revokes_and_recovery_stays_private(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()
        original = self.revision_fingerprint()

        self.floor_available = False

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.assertEqual(
            self.revision_fingerprint(),
            original,
        )

        self.floor_available = True

        self.assertEqual(self.advance_revision(), 8)

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(attempt_before)

        self.assert_durable_history(attempt_before)

        self.assert_pinned_authorities()

        print(
            "PASS: Unavailable independent revision floor revokes signed TLS receipt without state mutation"
        )

        print(
            "PASS: Restored persistent trust never automatically reactivates or resubmits publication"
        )

        print(
            "PASS: Persistent trusted revision lifecycle preserves irreversible financial history"
        )
