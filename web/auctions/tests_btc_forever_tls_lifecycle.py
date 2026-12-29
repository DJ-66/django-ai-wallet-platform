"""Disconnected encrypted payment and publication integration.

Existing synthetic funding, signing, and submission fixtures
remain unchanged. Actual TLS is used exclusively for read-only
payment and publisher verification.
"""

import tempfile
import time

from pathlib import Path
from threading import Event, Thread

from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_loopback_tls as tls
from . import tests_btc_forever_loopback_transport as wire
from . import tests_btc_forever_wire_lifecycle as lifecycle

from .btc_forever_loopback_tls import (
    LoopbackTLSRPCTransport,
    LoopbackTLSBTCPayTransport,
    LoopbackTLSSUITransport,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntime


FLAGS = {
    **lifecycle.FLAGS,
    "BTC_FOREVER_DISCONNECTED_TLS_ENABLED": True,
}


@override_settings(**FLAGS)
class DisconnectedTLSLifecycleTests(TransactionTestCase):

    # Bind qualified fixture helpers, not existing test methods.
    for helper in (
        "setUp",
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
    ):
        locals()[helper] = getattr(
            lifecycle.DisconnectedWireLifecycleTests,
            helper,
        )

    del helper

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.temporary = tempfile.TemporaryDirectory(
            prefix="fanz-tls-lifecycle-"
        )

        cls.addClassCleanup(
            cls.temporary.cleanup
        )

        ca_key, ca_cert = tls.certificate_authority(
            "Disposable encrypted lifecycle CA"
        )

        _, rogue_cert = tls.certificate_authority(
            "Disposable untrusted lifecycle CA"
        )

        cls.ca_pem = tls.pem(
            ca_cert
        ).decode("ascii")

        cls.rogue_pem = tls.pem(
            rogue_cert
        ).decode("ascii")

        key, certificate = tls.server_certificate(
            ca_key,
            ca_cert,
        )

        cls.context = tls.server_context(
            Path(cls.temporary.name) / "server",
            key,
            certificate,
        )

    def stop_server(self, server, thread):
        if server.handshake_gate is not None:
            server.handshake_gate.set()

        server.shutdown()
        server.server_close()

        thread.join(timeout=5)

        self.assertFalse(
            thread.is_alive()
        )

    def start_tls_server(self, role, responder):
        def guarded(request):
            try:
                self.assertIsNone(
                    request["authorization"]
                )

                status, headers, response = responder(
                    request
                )

                if not isinstance(
                    response,
                    (bytes, wire.SlowWire),
                ):
                    response = (
                        lifecycle.encode_wire_json(
                            response
                        ).encode("utf-8")
                    )

                return status, headers, response

            except Exception as exc:
                self.server_errors.append(
                    (role, type(exc).__name__, str(exc))
                )

                return (
                    500,
                    {},
                    b'{"error":"synthetic fixture failure"}',
                )

        server = tls.SyntheticTLSServer(
            ("127.0.0.1", 0),
            wire.Handler,
        )

        server.tls_context = self.context
        server.plaintext = False
        server.handshake_gate = None
        server.handshake_delay = 0
        server.connection_count = 0
        server.records = []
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

    def transport(self, role, ca_pem=None):
        options = {
            "port": self.servers[role].server_address[1],
            "ca_pem": (
                self.ca_pem
                if ca_pem is None
                else ca_pem
            ),
        }

        if role == "btcpay":
            return LoopbackTLSBTCPayTransport(
                store_id="synthetic-store",
                **options,
            )

        if role == "sui":
            return LoopbackTLSSUITransport(
                **options
            )

        return LoopbackTLSRPCTransport(
            role=role,
            wallet=(
                "synthetic-publisher"
                if role == "publisher"
                else None
            ),
            **options,
        )

    def create_runtime(self):
        self.runtime = ReadOnlyRuntime(
            publisher_transport=self.transports["publisher"],
            btc_payment_transport=self.transports["btc"],
            doge_payment_transport=self.transports["doge"],
            btcpay_transport=self.transports["btcpay"],
            sui_checkpoint_transport=self.transports["sui"],
            store_id="synthetic-store",
            expected_wallet="synthetic-publisher",
            timeout_seconds=self.timeout_seconds,
        )

    def setup_wire_payment(
        self,
        rail,
        timeout_seconds=2,
    ):
        self.initialize(rail)

        self.timeout_seconds = timeout_seconds

        for role in ("publisher", "btc", "doge"):
            self.start_tls_server(
                role,
                lambda request, role=role:
                    self.rpc_response(role, request),
            )

        self.start_tls_server(
            "btcpay",
            self.provider_response,
        )

        self.start_tls_server(
            "sui",
            self.sui_response,
        )

        self.assertEqual(
            len({
                server.server_address[1]
                for server in self.servers.values()
            }),
            5,
        )

        for role in self.servers:
            self.transports[role] = self.transport(role)

        self.create_runtime()

    def connections(self):
        return {
            role: server.connection_count
            for role, server
            in self.servers.items()
        }

    def assert_private_after_recovery(
        self,
        attempt_before,
    ):
        self.clear_records()

        before = self.connections()

        self.assertEqual(
            self.runtime.refresh_due(), []
        )

        self.assertEqual(
            self.connections(), before
        )

        self.assertEqual(
            self.routes(), set()
        )

        self.assert_state(
            "confirmed", False
        )

        self.assert_durable_history(
            attempt_before
        )

    def certificate_failure(self, rail, role):
        attempt_before = self.ready_visible_receipt(
            rail
        )

        before = self.connections()

        self.transports[role] = self.transport(
            role,
            ca_pem=self.rogue_pem,
        )

        self.create_runtime()

        self.assert_failed_refresh(
            attempt_before,
            expected_error="ReadOnlyRuntimeError",
        )

        after = self.connections()

        self.assertEqual(
            after[role],
            before[role] + 1,
        )

        self.assertEqual(
            self.servers[role].records,
            [],
        )

        if role != "publisher":
            self.assertEqual(
                self.routes(), set()
            )

            for other in before:
                if other != role:
                    self.assertEqual(
                        after[other],
                        before[other],
                    )

        self.transports[role] = self.transport(
            role
        )

        self.create_runtime()

        self.assert_private_after_recovery(
            attempt_before
        )

    def test_btc_payment_and_refresh_over_tls(self):
        self.assert_successful_refresh("btc")

        print(
            "PASS: BTC encrypted payment-to-publication lifecycle"
        )

    def test_doge_payment_and_refresh_over_tls(self):
        self.assert_successful_refresh("doge")

        print(
            "PASS: DOGE encrypted payment-to-publication lifecycle"
        )

    def test_sui_payment_and_refresh_over_tls(self):
        self.assert_successful_refresh("sui")

        print(
            "PASS: SUI encrypted payment-to-publication lifecycle"
        )

    def test_btcpay_certificate_failure_revokes_receipt(self):
        self.certificate_failure(
            "btc", "btcpay"
        )

        print(
            "PASS: BTCPay TLS trust failure revokes receipt before HTTP"
        )

        print(
            "PASS: Restored provider trust never automatically reactivates receipt"
        )

    def test_publisher_certificate_failure_revokes_receipt(self):
        self.certificate_failure(
            "btc", "publisher"
        )

        print(
            "PASS: Publisher TLS trust failure commits visibility revocation"
        )

        print(
            "PASS: Restored publisher trust never resubmits publication"
        )

    def test_sui_certificate_failure_preserves_payment_binding(self):
        self.certificate_failure(
            "sui", "sui"
        )

        print(
            "PASS: SUI TLS trust failure preserves durable payment binding"
        )

    def test_tls_handshake_deadline_revokes_without_retry(self):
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

        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 4.0)

        after = self.connections()

        self.assertEqual(
            after["btcpay"],
            before["btcpay"] + 1,
        )

        self.assertEqual(
            self.routes(), set()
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

        print(
            "PASS: Actual TLS handshake deadline commits receipt revocation"
        )

        print(
            "PASS: TLS handshake timeout never retries or downgrades"
        )

    def test_disabled_refresh_gate_blocks_all_tls_connections(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        with self.settings(
            BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.runtime.refresh_due()

        self.assertEqual(
            self.connections(), before
        )

        self.assertEqual(
            self.routes(), set()
        )

        self.assert_state(
            "confirmed", True
        )

        self.assert_durable_history(
            attempt_before
        )

        print(
            "PASS: Independent refresh gate prevents all TLS connections"
        )

    def test_tls_emergency_disable_revokes_without_connection(self):
        attempt_before = self.ready_visible_receipt()

        before = self.connections()

        with self.settings(
            BTC_FOREVER_DISCONNECTED_TLS_ENABLED=False
        ):
            self.assert_failed_refresh(
                attempt_before,
                expected_error="ReadOnlyRuntimeError",
            )

        self.assertEqual(
            self.connections(), before
        )

        self.assertEqual(
            self.routes(), set()
        )

        self.assert_private_after_recovery(
            attempt_before
        )

        print(
            "PASS: TLS emergency disable revokes stale visibility without network access"
        )

        print(
            "PASS: TLS gate restoration cannot automatically reactivate private receipt"
        )

        print(
            "PASS: Encrypted lifecycle preserves irreversible financial history"
        )
