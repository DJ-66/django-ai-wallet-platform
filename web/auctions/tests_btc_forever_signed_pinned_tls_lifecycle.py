"""Actual signed approval, pinned TLS, and payment lifecycle qualification.

All five TLS servers run inside the disposable internal qualification
network. The approval signing key and TLS certificate authorities are
synthetic and ephemeral.

Financial funding, signing and submission remain synthetic in-process
fixtures. No production endpoint or real payment is used.
"""

import time

from copy import deepcopy
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

from django.test import TransactionTestCase, override_settings

from . import btc_forever_signed_endpoint_approval as approval

from . import tests_btc_forever_pinned_tls_lifecycle as pinned_lifecycle

from .btc_forever_signed_pinned_tls import (
    SignedPinnedTLSLabTransport,
)


FLAGS = {
    **pinned_lifecycle.FLAGS,
    "BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED": True,
    "BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED": True,
}


@override_settings(**FLAGS)
class SignedPinnedTLSLifecycleTests(TransactionTestCase):

    # Reuse qualified fixtures without inheriting or duplicating
    # the existing nine pinned TLS lifecycle test methods.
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
    ):
        locals()[helper] = getattr(
            pinned_lifecycle.PinnedTLSLifecycleTests,
            helper,
        )

    del helper

    def setUp(self):
        pinned_lifecycle.PinnedTLSLifecycleTests.setUp(self)

        self.approval_key = Ed25519PrivateKey.generate()

        self.approval_public_key = (
            self.approval_key.public_key().public_bytes(
                Encoding.Raw,
                PublicFormat.Raw,
            )
        )

        self.trusted_revision = 7
        self.revision_source_available = True

        self.manifest_bytes = None
        self.manifest_signature = None
        self.manifest_expires_at = None

        self.revision_reads = 0

    def read_trusted_revision(self):
        self.revision_reads += 1

        if not self.revision_source_available:
            raise RuntimeError(
                "Synthetic trusted revision source unavailable"
            )

        return self.trusted_revision

    def create_signed_approval(self):
        # Approval is created only after all five actual disposable
        # servers have their final assigned ports.
        self.assertEqual(
            set(self.bindings),
            set(approval.ROLES),
        )

        now = int(time.time())

        self.manifest_expires_at = now + 600

        document = {
            "schema": 1,
            "purpose": approval.PURPOSE,
            "scope": approval.SCOPE,
            "revision": self.trusted_revision,
            "valid_from": now - 60,
            "expires_at": self.manifest_expires_at,
            "bindings": deepcopy(self.bindings),
        }

        self.manifest_bytes = approval.canonical_manifest_bytes(
            document
        )

        self.manifest_signature = self.approval_key.sign(
            self.manifest_bytes
        )

    def transport(self, role, ca_pem=None, signature=None):
        if self.manifest_bytes is None:
            self.create_signed_approval()

        trust = (
            self.ca_pem
            if ca_pem is None
            else ca_pem
        )

        options = {
            "role": role,
            "manifest_bytes": self.manifest_bytes,
            "signature": (
                self.manifest_signature
                if signature is None
                else signature
            ),
            "trusted_public_key": self.approval_public_key,
            "trusted_revision_reader": self.read_trusted_revision,
            "requested_bindings": deepcopy(self.bindings),
            "ca_pem": trust,
        }

        if role == "publisher":
            options["wallet"] = "synthetic-publisher"

        elif role == "btcpay":
            options["store_id"] = "synthetic-store"

        return SignedPinnedTLSLabTransport(
            **options
        )

    def rebuild_signed_runtime(self):
        self.create_signed_approval()

        for role in approval.ROLES:
            self.transports[role] = self.transport(role)

        self.create_runtime()

    def assert_signed_refresh(self, rail):
        self.assert_successful_refresh(rail)

        self.assert_pinned_authorities()

        self.assertGreater(
            self.revision_reads,
            0,
        )

        self.assertEqual(
            self.revision_reads % 2,
            0,
        )

        for transport in self.transports.values():
            self.assertIs(
                type(transport),
                SignedPinnedTLSLabTransport,
            )

        self.assertGreater(
            sum(self.connections().values()),
            0,
        )

    def assert_no_connection_refresh_failure(
        self,
        attempt_before,
        before,
    ):
        self.assert_failed_refresh(
            attempt_before,
            expected_error="ReadOnlyRuntimeError",
        )

        self.assertEqual(
            self.connections(),
            before,
        )

        self.assertEqual(
            self.routes(),
            set(),
        )

        self.assert_durable_history(
            attempt_before
        )

    def test_btc_payment_and_receipt_refresh_over_signed_pinned_tls(self):
        self.assert_signed_refresh("btc")

        print(
            "PASS: BTC signed pinned TLS payment-to-publication lifecycle"
        )

    def test_doge_payment_and_receipt_refresh_over_signed_pinned_tls(self):
        self.assert_signed_refresh("doge")

        print(
            "PASS: DOGE signed pinned TLS payment-to-publication lifecycle"
        )

    def test_sui_payment_and_receipt_refresh_over_signed_pinned_tls(self):
        self.assert_signed_refresh("sui")

        print(
            "PASS: SUI signed pinned TLS payment-to-publication lifecycle"
        )

    def test_expired_signed_approval_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        with patch.object(
            approval.time,
            "time",
            return_value=self.manifest_expires_at,
        ):
            self.assert_no_connection_refresh_failure(
                attempt_before,
                before,
            )

        # Renew the synthetic approval explicitly. Recovery of
        # approval must not automatically republish the receipt.
        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Expired signed approval revokes visibility before network access"
        )

        print(
            "PASS: Renewed signed approval cannot automatically reactivate a private receipt"
        )

    def test_changed_trusted_revision_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        self.trusted_revision = 8

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Changed trusted revision revokes receipt without opening a socket"
        )

    def test_invalid_signature_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        rogue_key = Ed25519PrivateKey.generate()

        self.transports["btcpay"] = self.transport(
            "btcpay",
            signature=rogue_key.sign(self.manifest_bytes),
        )

        self.create_runtime()

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.transports["btcpay"] = self.transport(
            "btcpay"
        )

        self.create_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Invalid signed approval revokes receipt before actual TLS connection"
        )

    def test_signed_boundary_emergency_disable_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        revision_reads_before = self.revision_reads

        with self.settings(
            BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED=False,
        ):
            self.assert_no_connection_refresh_failure(
                attempt_before,
                before,
            )

        self.assertEqual(
            self.revision_reads,
            revision_reads_before,
        )

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Signed boundary emergency disable revokes without transport or revision access"
        )

    def test_revision_revoked_during_actual_tls_response(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        server = self.servers["btcpay"]

        original_responder = server.responder

        def revoked_after_response(request):
            response = original_responder(request)

            # Authentication and actual encrypted HTTP request
            # have already succeeded. Revoke before the response
            # can be accepted by the signed client boundary.
            self.trusted_revision = 8

            return response

        server.responder = revoked_after_response

        try:
            self.assert_failed_refresh(
                attempt_before,
                expected_error="ReadOnlyRuntimeError",
            )

        finally:
            server.responder = original_responder

        after = self.connections()

        self.assertEqual(
            after["btcpay"],
            before["btcpay"] + 1,
        )

        self.assertEqual(
            len(server.records),
            1,
        )

        for role in before:
            if role != "btcpay":
                self.assertEqual(
                    after[role],
                    before[role],
                )

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Revocation during actual encrypted response prevents response acceptance"
        )

        print(
            "PASS: Revoked in-flight TLS response never triggers retry or alternate destination"
        )

    def test_restored_trusted_revision_source_cannot_reactivate_or_resubmit(self):
        attempt_before = self.ready_visible_receipt("btc")

        before = self.connections()

        self.revision_source_available = False

        self.assert_no_connection_refresh_failure(
            attempt_before,
            before,
        )

        self.revision_source_available = True

        # Restore the trusted source using a new independently
        # signed synthetic revision, not an older revision.
        self.trusted_revision = 8

        self.rebuild_signed_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

        self.assert_durable_history(
            attempt_before
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Restored trusted revision source never automatically reactivates or resubmits publication"
        )

        print(
            "PASS: Signed pinned TLS lifecycle preserves irreversible financial history"
        )
