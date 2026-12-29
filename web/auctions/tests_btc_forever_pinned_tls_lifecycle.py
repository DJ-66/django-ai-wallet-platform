"""Actual pinned TLS payment and publication lifecycle integration.

All HTTP peers bind to the application's own disposable
qualification-network address. Certificates and payment proofs
are synthetic. Funding, signing and submission remain the
previously qualified in-process synthetic fixtures.

No external provider, production credential or actual financial
operation is used.
"""

import tempfile
import time

from copy import deepcopy
from pathlib import Path
from threading import Event, Thread

from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_loopback_tls as tls
from . import tests_btc_forever_loopback_transport as wire
from . import tests_btc_forever_wire_lifecycle as wire_lifecycle
from . import tests_btc_forever_tls_lifecycle as lifecycle
from . import tests_btc_forever_pinned_tls_lab as pinned

from .btc_forever_endpoint_policy import (
    ROLES,
    ReadOnlyEndpointPolicy,
)
from .btc_forever_pinned_tls_lab import (
    PinnedTLSLabRPCTransport,
    PinnedTLSLabBTCPayTransport,
    PinnedTLSLabSUITransport,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_wall import public_receipt


FLAGS = {
    **lifecycle.FLAGS,
    "BTC_FOREVER_ENDPOINT_POLICY_ENABLED": True,
    "BTC_FOREVER_PINNED_TLS_LAB_ENABLED": True,
}


@override_settings(**FLAGS)
class PinnedTLSLifecycleTests(TransactionTestCase):

    # Bind existing qualified helpers without inheriting or
    # duplicating any existing test methods.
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
    ):
        locals()[helper] = getattr(
            lifecycle.DisconnectedTLSLifecycleTests,
            helper,
        )

    del helper

    def setUp(self):
        lifecycle.DisconnectedTLSLifecycleTests.setUp(
            self
        )

        self.address = pinned.qualification_address()

        self.temporary = tempfile.TemporaryDirectory(
            prefix="fanz-pinned-tls-lifecycle-"
        )

        self.addCleanup(
            self.temporary.cleanup
        )

        self.directory = Path(
            self.temporary.name
        )

        self.ca_key, self.ca_cert = (
            tls.certificate_authority(
                "Disposable pinned lifecycle qualification CA"
            )
        )

        _, rogue_cert = tls.certificate_authority(
            "Disposable untrusted lifecycle CA"
        )

        self.ca_pem = tls.pem(
            self.ca_cert
        ).decode("ascii")

        self.rogue_pem = tls.pem(
            rogue_cert
        ).decode("ascii")

        self.bindings = {}

    def start_pinned_server(self, role, responder):
        hostname = (
            role + ".lifecycle.synthetic.invalid"
        )

        key, certificate = pinned.dns_certificate(
            self.ca_key,
            self.ca_cert,
            hostname,
        )

        context = tls.server_context(
            self.directory / role,
            key,
            certificate,
        )

        server = tls.SyntheticTLSServer(
            (self.address, 0),
            pinned.AuthorityRecordingHandler,
        )

        server.tls_context = context
        server.plaintext = False
        server.handshake_gate = None
        server.handshake_delay = 0
        server.connection_count = 0
        server.records = []
        server.authorities = []

        port = server.server_address[1]

        def guarded(request):
            try:
                self.assertIsNone(
                    request["authorization"]
                )

                self.assertEqual(
                    server.authorities[-1],
                    hostname + ":" + str(port),
                )

                status, headers, response = responder(
                    request
                )

                if not isinstance(
                    response,
                    (bytes, wire.SlowWire),
                ):
                    response = (
                        wire_lifecycle.encode_wire_json(
                            response
                        ).encode("utf-8")
                    )

                return status, headers, response

            except Exception as exc:
                self.server_errors.append(
                    (
                        role,
                        type(exc).__name__,
                        str(exc),
                    )
                )

                return (
                    500,
                    {},
                    b'{"error":"synthetic fixture failure"}',
                )

        server.responder = guarded

        thread = Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

        thread.start()

        self.servers[role] = server

        self.addCleanup(
            self.stop_server,
            server,
            thread,
        )

        self.bindings[role] = {
            "hostname": hostname,
            "ipv4": self.address,
            "port": port,
        }

    def transport(self, role, ca_pem=None):
        trust = (
            self.ca_pem
            if ca_pem is None
            else ca_pem
        )

        if role == "btcpay":
            return PinnedTLSLabBTCPayTransport(
                endpoint_policy=self.policy,
                store_id="synthetic-store",
                ca_pem=trust,
            )

        if role == "sui":
            return PinnedTLSLabSUITransport(
                endpoint_policy=self.policy,
                ca_pem=trust,
            )

        return PinnedTLSLabRPCTransport(
            endpoint_policy=self.policy,
            role=role,
            ca_pem=trust,
            wallet=(
                "synthetic-publisher"
                if role == "publisher"
                else None
            ),
        )

    def setup_wire_payment(
        self,
        rail,
        timeout_seconds=2,
    ):
        self.initialize(rail)

        self.timeout_seconds = timeout_seconds

        for role in ("publisher", "btc", "doge"):
            self.start_pinned_server(
                role,
                lambda request, role=role:
                    self.rpc_response(role, request),
            )

        self.start_pinned_server(
            "btcpay",
            self.provider_response,
        )

        self.start_pinned_server(
            "sui",
            self.sui_response,
        )

        self.policy = ReadOnlyEndpointPolicy(
            approved_bindings=deepcopy(self.bindings),
            requested_bindings=deepcopy(self.bindings),
        )

        self.assertEqual(
            set(self.bindings),
            set(ROLES),
        )

        self.assertEqual(
            len({
                server.server_address
                for server in self.servers.values()
            }),
            5,
        )

        for role in ROLES:
            self.transports[role] = (
                self.transport(role)
            )

        self.create_runtime()

    def assert_pinned_authorities(self):
        for role, server in self.servers.items():
            binding = self.bindings[role]

            expected = (
                binding["hostname"]
                + ":"
                + str(binding["port"])
            )

            self.assertTrue(
                all(
                    authority == expected
                    for authority in server.authorities
                )
            )

        self.assert_no_server_errors()

    def test_btc_payment_and_receipt_refresh_over_pinned_tls(self):
        self.assert_successful_refresh(
            "btc"
        )

        self.assert_pinned_authorities()

        print(
            "PASS: BTC policy-bound pinned TLS publication lifecycle"
        )

    def test_doge_payment_and_receipt_refresh_over_pinned_tls(self):
        self.assert_successful_refresh(
            "doge"
        )

        self.assert_pinned_authorities()

        print(
            "PASS: DOGE policy-bound pinned TLS publication lifecycle"
        )

    def test_sui_payment_and_receipt_refresh_over_pinned_tls(self):
        self.assert_successful_refresh(
            "sui"
        )

        self.assert_pinned_authorities()

        print(
            "PASS: SUI policy-bound pinned TLS publication lifecycle"
        )

    def test_pinned_provider_trust_failure_revokes_receipt(self):
        self.certificate_failure(
            "btc", "btcpay"
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Pinned provider certificate failure revokes receipt"
        )

        print(
            "PASS: Restored pinned provider trust cannot reactivate private receipt"
        )

    def test_publisher_hostname_failure_revokes_receipt(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        publisher = self.servers["publisher"]

        original_context = publisher.tls_context

        publisher.tls_context = (
            self.servers["btc"].tls_context
        )

        try:
            self.assert_failed_refresh(
                attempt_before,
                expected_error="ReadOnlyRuntimeError",
            )

        finally:
            publisher.tls_context = original_context

        self.assertEqual(
            publisher.connection_count,
            before["publisher"] + 1,
        )

        self.assertEqual(
            publisher.records,
            [],
        )

        self.assert_private_after_recovery(
            attempt_before
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Pinned publisher hostname mismatch revokes receipt before HTTP"
        )

        print(
            "PASS: Restored publisher identity never resubmits publication"
        )

    def test_pinned_handshake_deadline_revokes_without_retry(self):
        attempt_before = self.ready_visible_receipt(
            "btc",
            timeout_seconds=1,
        )

        before = self.connections()

        gate = Event()

        self.servers["btcpay"].handshake_gate = gate

        started = time.monotonic()

        try:
            self.assert_failed_refresh(
                attempt_before,
                expected_error="ReadOnlyRuntimeError",
            )

        finally:
            gate.set()

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(
            elapsed, 0.7
        )

        self.assertLess(
            elapsed, 4.0
        )

        after = self.connections()

        self.assertEqual(
            after["btcpay"],
            before["btcpay"] + 1,
        )

        self.assertEqual(
            self.routes(),
            set(),
        )

        for role in before:
            if role != "btcpay":
                self.assertEqual(
                    after[role],
                    before[role],
                )

        self.assert_private_after_recovery(
            attempt_before
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Pinned TLS handshake deadline commits visibility revocation"
        )

        print(
            "PASS: Pinned TLS handshake failure never retries or falls back"
        )

    def test_endpoint_policy_disable_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        with self.settings(
            BTC_FOREVER_ENDPOINT_POLICY_ENABLED=False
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
            self.routes(), set()
        )

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Endpoint policy disable revokes without opening any socket"
        )

    def test_pinned_lab_gate_disable_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        with self.settings(
            BTC_FOREVER_PINNED_TLS_LAB_ENABLED=False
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
            self.routes(), set()
        )

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: Pinned TLS lab emergency disable revokes without a connection"
        )

        print(
            "PASS: Restoring endpoint gates cannot reactivate a private receipt"
        )

    def test_unapproved_endpoint_change_preserves_durable_history(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        requested = deepcopy(
            self.bindings
        )

        requested["publisher"]["hostname"] = (
            "unapproved.synthetic.invalid"
        )

        with self.assertRaisesRegex(
            PublicationPreparationError,
            "^Requested endpoint binding not approved$",
        ):
            ReadOnlyEndpointPolicy(
                approved_bindings=deepcopy(
                    self.bindings
                ),
                requested_bindings=requested,
            )

        self.assertEqual(
            self.connections(),
            before,
        )

        self.assertEqual(
            self.routes(),
            set(),
        )

        row = self.assert_state(
            "confirmed", True
        )

        # The existing stale receipt remains excluded from
        # public output. Invalid replacement configuration
        # creates no transport and no publication mutation.
        self.assertIsNone(
            public_receipt(row.txid)
        )

        self.assert_durable_history(
            attempt_before
        )

        self.assert_pinned_authorities()

        print(
            "PASS: Unapproved endpoint change creates no connection or mutation"
        )

        print(
            "PASS: Pinned lifecycle preserves irreversible financial history"
        )
