"""Disconnected wire-level payment and publication qualification.

Only synthetic payment and publisher fixtures are exposed through
temporary numeric IPv4 loopback HTTP servers.

Funding and signing remain synthetic. Submission remains an
in-process synthetic operation. The actual HTTP boundary is
read-only and cannot submit transactions.
"""

import json
import time

from datetime import timedelta
from decimal import Decimal
from threading import Event, Thread

from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import tests_btc_forever_readonly_runtime as runtime_tests
from . import tests_btc_forever_loopback_transport as wire_tests

from .btc_forever_loopback_transport import (
    LoopbackRPCTransport,
    LoopbackBTCPayTransport,
    LoopbackSUITransport,
)
from .btc_forever_mainnet_observation import OBSERVATION_METHODS
from .btc_forever_payment_reverification import PAYMENT_RPC_METHODS
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_readonly_runtime import ReadOnlyRuntime
from .btc_forever_wall import public_receipt

from .models import (
    BTCForeverPublication,
    BTCForeverSubmissionAttempt,
)


FLAGS = {
    **runtime_tests.FLAGS,
    "BTC_FOREVER_DISCONNECTED_TRANSPORT_ENABLED": True,
}


def encode_wire_json(value):
    """Preserve exact synthetic decimal values as JSON numbers."""

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Nonfinite synthetic decimal")

        return str(value)

    if isinstance(value, dict):
        return "{" + ",".join(
            json.dumps(key) + ":" + encode_wire_json(item)
            for key, item in value.items()
        ) + "}"

    if isinstance(value, (tuple, list)):
        return "[" + ",".join(
            encode_wire_json(item)
            for item in value
        ) + "]"

    return json.dumps(value, allow_nan=False)


@override_settings(**FLAGS)
class DisconnectedWireLifecycleTests(TransactionTestCase):

    # Reuse existing qualified fixture helpers without inheriting
    # their test methods or changing any baseline test identity.
    fixture_class = runtime_tests.ReadOnlyRuntimeTests

    initialize = fixture_class.initialize
    snapshot = fixture_class.snapshot
    btcpay_fixture = fixture_class.btcpay_fixture
    sui_fixture = fixture_class.sui_fixture

    prepare = fixture_class.prepare
    row = fixture_class.row
    submit = fixture_class.submit
    release = fixture_class.release
    attempt = fixture_class.attempt
    attempt_binding = fixture_class.attempt_binding

    payment = fixture_class.payment
    assert_state = fixture_class.assert_state
    assert_payment_preserved = fixture_class.assert_payment_preserved

    def setUp(self):
        self.servers = {}
        self.transports = {}
        self.server_errors = []
        self.provider_timeout = None

        self.addCleanup(
            self.assert_no_server_errors
        )

    def assert_no_server_errors(self):
        self.assertEqual(
            self.server_errors,
            [],
            "Unexpected synthetic HTTP fixture failure",
        )

    def start_server(self, role, responder):

        def guarded_responder(request):
            try:
                self.assertIsNone(
                    request["authorization"]
                )

                status, headers, response = responder(
                    request
                )

                if not isinstance(response, bytes):
                    response = encode_wire_json(
                        response
                    ).encode("utf-8")

                return status, headers, response

            except Exception as exc:
                self.server_errors.append(
                    (role, type(exc).__name__, str(exc))
                )

                return 500, {}, b'{"error":"fixture failure"}'

        server = wire_tests.LocalServer(
            ("127.0.0.1", 0),
            wire_tests.Handler,
        )

        server.records = []
        server.responder = guarded_responder

        thread = Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

        thread.start()

        self.addCleanup(
            self.stop_server,
            server,
            thread,
        )

        self.servers[role] = server

        self.assertEqual(
            server.server_address[0],
            "127.0.0.1",
        )

        return server.server_address[1]

    def stop_server(self, server, thread):
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

        self.assertFalse(
            thread.is_alive()
        )

    def rpc_response(self, role, request):
        self.assertEqual(
            request["method"],
            "POST",
        )

        self.assertEqual(
            request["path"],
            (
                "/wallet/synthetic-publisher"
                if role == "publisher"
                else "/"
            ),
        )

        body = request["body"]

        self.assertEqual(
            set(body),
            {"jsonrpc", "id", "method", "params"},
        )

        self.assertEqual(body["jsonrpc"], "1.0")
        self.assertIsInstance(body["params"], list)
        self.assertRegex(body["id"], r"^[0-9a-f]{32}$")

        method = body["method"]
        params = tuple(body["params"])

        allowed = (
            OBSERVATION_METHODS
            if role == "publisher"
            else PAYMENT_RPC_METHODS
        )

        self.assertIn(method, allowed)

        try:
            if role == "publisher":
                self.assertIsNotNone(self.rpc)

                result = self.rpc(
                    method,
                    *params,
                )

            else:
                self.assertEqual(role, self.rail)

                result = self.fixture[3][
                    (method, *params)
                ]

        except BitcoinRPCError as exc:
            return 500, {}, {
                "id": body["id"],
                "result": None,
                "error": {
                    "code": exc.code,
                    "message": "Synthetic RPC error",
                },
            }

        return 200, {}, {
            "id": body["id"],
            "result": result,
            "error": None,
        }

    def provider_response(self, request):
        self.assertIn(self.rail, {"btc", "doge"})
        self.assertEqual(request["method"], "GET")
        self.assertIsNone(request["body"])

        invoice = self.fixture[1]
        invoice_id = invoice["id"]

        if self.provider_timeout is not None:
            self.provider_timeout.wait(timeout=5)

        if request["path"] == (
            "/api/v1/stores/synthetic-store/invoices/"
            + invoice_id
        ):
            return 200, {}, invoice

        self.assertEqual(
            request["path"],
            "/api/v1/invoices/"
            + invoice_id
            + "/payment-methods",
        )

        return 200, {}, self.fixture[2]

    def sui_response(self, request):
        self.assertEqual(self.rail, "sui")

        self.assertEqual(
            request["method"],
            "POST",
        )

        self.assertEqual(
            request["path"],
            "/v1/payments/verify",
        )

        self.assertEqual(
            request["body"],
            {
                "tx_digest": self.digest,
                "recipient_address": self.recipient,
                "minimum_amount_mist": "1000000000",
                "require_checkpoint": True,
            },
        )

        return 200, {}, self.fixture[1]

    def setup_wire_payment(self, rail, timeout_seconds=2):
        self.initialize(rail)

        for role in ("publisher", "btc", "doge"):
            port = self.start_server(
                role,
                lambda request, role=role:
                    self.rpc_response(role, request),
            )

            self.transports[role] = LoopbackRPCTransport(
                port=port,
                role=role,
                wallet=(
                    "synthetic-publisher"
                    if role == "publisher"
                    else None
                ),
            )

        provider_port = self.start_server(
            "btcpay",
            self.provider_response,
        )

        sui_port = self.start_server(
            "sui",
            self.sui_response,
        )

        self.transports["btcpay"] = (
            LoopbackBTCPayTransport(
                port=provider_port,
                store_id="synthetic-store",
            )
        )

        self.transports["sui"] = LoopbackSUITransport(
            port=sui_port,
        )

        self.assertEqual(
            len({
                server.server_address[1]
                for server in self.servers.values()
            }),
            5,
        )

        self.runtime = ReadOnlyRuntime(
            publisher_transport=self.transports["publisher"],
            btc_payment_transport=self.transports["btc"],
            doge_payment_transport=self.transports["doge"],
            btcpay_transport=self.transports["btcpay"],
            sui_checkpoint_transport=self.transports["sui"],
            store_id="synthetic-store",
            expected_wallet="synthetic-publisher",
            timeout_seconds=timeout_seconds,
        )

    def routes(self):
        return {
            role
            for role, server in self.servers.items()
            if server.records
        }

    def payment_routes(self):
        if self.rail == "sui":
            return {"sui"}

        return {"btcpay", self.rail}

    def clear_records(self):
        for server in self.servers.values():
            server.records.clear()

    def assert_wire_boundaries(self):
        ids = []

        for role in ("publisher", "btc", "doge"):
            allowed = (
                OBSERVATION_METHODS
                if role == "publisher"
                else PAYMENT_RPC_METHODS
            )

            for record in self.servers[role].records:
                body = record["body"]

                self.assertIn(
                    body["method"], allowed
                )

                self.assertNotIn(
                    body["method"],
                    {
                        "sendrawtransaction",
                        "signrawtransactionwithwallet",
                        "fundrawtransaction",
                        "sendtoaddress",
                        "walletpassphrase",
                        "lockunspent",
                    },
                )

                ids.append(body["id"])

        self.assertEqual(
            len(ids), len(set(ids))
        )

        for record in self.servers["btcpay"].records:
            self.assertEqual(
                record["method"], "GET"
            )

            self.assertIsNone(record["body"])

        for record in self.servers["sui"].records:
            self.assertEqual(
                record["method"], "POST"
            )

            self.assertEqual(
                record["path"],
                "/v1/payments/verify",
            )

            self.assertTrue(
                record["body"]["require_checkpoint"]
            )

        self.assert_no_server_errors()

    def assert_durable_history(self, attempt_before):
        row = self.row()

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [row.signed_hex],
        )

        self.assertEqual(
            self.funding_rpc.signs, 1
        )

        self.assertEqual(
            row.inputs.count(), 1
        )

        self.assertEqual(
            BTCForeverSubmissionAttempt.objects.filter(
                publication=row
            ).count(),
            1,
        )

        self.assert_payment_preserved()
        self.assert_wire_boundaries()

        return row

    def ready_visible_receipt(
        self,
        rail="btc",
        timeout_seconds=2,
    ):
        self.setup_wire_payment(
            rail,
            timeout_seconds=timeout_seconds,
        )

        # Funding and signing use the existing synthetic fixture.
        # Payment reverification traverses actual HTTP.
        self.prepare()

        self.assertEqual(
            self.routes(),
            self.payment_routes(),
        )

        self.clear_records()

        # Submission itself remains entirely in-process and
        # synthetic. The irreversible claim is still durable.
        self.assertEqual(
            self.submit(),
            "submitted",
        )

        self.assertEqual(
            self.routes(),
            self.payment_routes(),
        )

        self.rpc.confirmed()

        self.clear_records()

        # Explicit release uses the real read-only HTTP transport
        # for both publisher observation and payment verification.
        self.assertTrue(
            self.release(
                rpc=self.runtime.publisher_rpc
            )
        )

        row = self.assert_state(
            "confirmed", True
        )

        self.assertIsNotNone(
            public_receipt(row.txid)
        )

        self.assertEqual(
            self.routes(),
            self.payment_routes() | {"publisher"},
        )

        self.assert_wire_boundaries()

        attempt_before = self.attempt_binding()

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            verified_at=(
                timezone.now() - timedelta(hours=2)
            ),
        )

        self.assertIsNone(
            public_receipt(row.txid)
        )

        self.clear_records()

        return attempt_before

    def assert_successful_refresh(self, rail):
        attempt_before = self.ready_visible_receipt(rail)

        verified_before = self.row().verified_at

        self.assertEqual(
            self.runtime.refresh_due(),
            [{
                "publication_id": self.journal_id,
                "result": "refreshed",
            }],
        )

        row = self.assert_state(
            "confirmed", True
        )

        self.assertGreater(
            row.verified_at,
            verified_before,
        )

        self.assertIsNotNone(
            public_receipt(row.txid)
        )

        self.assertEqual(
            self.routes(),
            self.payment_routes() | {"publisher"},
        )

        self.assert_durable_history(
            attempt_before
        )

        self.clear_records()

        # A newly verified receipt does not trigger another batch
        # operation or another request to any HTTP server.
        self.assertEqual(
            self.runtime.refresh_due(),
            [],
        )

        self.assertEqual(
            self.routes(), set()
        )

    def assert_failed_refresh(self, attempt_before, expected_error):
        self.assertEqual(
            self.runtime.refresh_due(),
            [{
                "publication_id": self.journal_id,
                "result": "failed", "error": expected_error,
            }],
        )

        row = self.assert_state(
            "confirmed", False
        )

        self.assertIsNone(
            public_receipt(row.txid)
        )

        self.assert_durable_history(
            attempt_before
        )

    def test_btc_payment_and_receipt_refresh_over_http(self):
        self.assert_successful_refresh("btc")

        print(
            "PASS: BTC wire-level payment-to-release lifecycle"
        )

        print(
            "PASS: BTC receipt renewed through actual HTTP"
        )

    def test_doge_payment_and_receipt_refresh_over_http(self):
        self.assert_successful_refresh("doge")

        print(
            "PASS: DOGE wire-level payment-to-release lifecycle"
        )

        print(
            "PASS: DOGE exact independent HTTP chain route"
        )

    def test_sui_payment_and_receipt_refresh_over_http(self):
        self.assert_successful_refresh("sui")

        print(
            "PASS: SUI wire-level payment-to-release lifecycle"
        )

        print(
            "PASS: Exact SUI checkpoint binding preserved over HTTP"
        )

    def test_provider_verification_failure_revokes_over_http(self):
        attempt_before = self.ready_visible_receipt()

        original_status = self.fixture[1]["status"]

        self.fixture[1]["status"] = "New"

        self.assert_failed_refresh(
            attempt_before, expected_error='BTCForeverError'
        )

        self.assertIn(
            "btcpay", self.routes()
        )

        self.assertNotIn(
            "publisher", self.routes()
        )

        # Repairing the synthetic provider does not automatically
        # reactivate the now-private publication.
        self.fixture[1]["status"] = original_status

        self.clear_records()

        self.assertEqual(
            self.runtime.refresh_due(), []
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

        print(
            "PASS: HTTP provider verification failure revokes visibility"
        )

        print(
            "PASS: Provider recovery never automatically reactivates receipt"
        )

    def test_publisher_verification_failure_revokes_over_http(self):
        attempt_before = self.ready_visible_receipt()

        self.rpc.fake.chain["chain"] = "test"

        self.assert_failed_refresh(
            attempt_before, expected_error='PublicationPreparationError'
        )

        self.assertIn(
            "publisher", self.routes()
        )

        self.rpc.fake.chain["chain"] = "main"

        self.clear_records()

        self.assertEqual(
            self.runtime.refresh_due(), []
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

        print(
            "PASS: HTTP publisher identity failure revokes visibility"
        )

        print(
            "PASS: Publisher recovery never resubmits publication"
        )

    def test_provider_http_deadline_revokes_without_retry(self):
        attempt_before = self.ready_visible_receipt(
            timeout_seconds=1
        )

        self.provider_timeout = Event()

        started = time.monotonic()

        try:
            self.assert_failed_refresh(
                attempt_before, expected_error='ReadOnlyRuntimeError'
            )

        finally:
            self.provider_timeout.set()

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(
            elapsed, 0.8
        )

        self.assertLess(
            elapsed, 4.0
        )

        self.assertEqual(
            len(self.servers["btcpay"].records),
            1,
        )

        self.assertEqual(
            self.routes(),
            {"btcpay"},
        )

        self.provider_timeout = None

        self.clear_records()

        self.assertEqual(
            self.runtime.refresh_due(), []
        )

        self.assertEqual(
            self.routes(), set()
        )

        self.assert_durable_history(
            attempt_before
        )

        print(
            "PASS: Actual HTTP deadline failure commits visibility revocation"
        )

        print(
            "PASS: Timed-out provider request never automatically retried"
        )

    def test_independent_refresh_gate_blocks_all_wire_requests(self):
        attempt_before = self.ready_visible_receipt()

        with self.settings(
            BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.runtime.refresh_due()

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
            "PASS: Disabled automatic refresh prevents all HTTP requests"
        )

    def test_wire_mutation_boundaries_preserve_durable_history(self):
        attempt_before = self.ready_visible_receipt()

        methods = (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "fundrawtransaction",
            "sendtoaddress",
            "walletpassphrase",
            "lockunspent",
        )

        for role in ("publisher", "btc", "doge"):
            for method in methods:
                with self.subTest(
                    role=role,
                    method=method,
                ):
                    with self.assertRaises(
                        PublicationPreparationError
                    ):
                        self.transports[role](
                            method=method,
                            params=(),
                            timeout_seconds=1,
                        )

        with self.assertRaises(
            PublicationPreparationError
        ):
            self.transports["btcpay"](
                method="POST",
                path="/api/v1/stores/synthetic-store/invoices",
                timeout_seconds=1,
            )

        with self.assertRaises(
            PublicationPreparationError
        ):
            self.transports["sui"](
                tx_digest="1" * 43,
                recipient_address="0x" + "a" * 64,
                minimum_amount_mist=1000000000,
                require_checkpoint=False,
                timeout_seconds=1,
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
            "PASS: Mutation requests blocked before actual HTTP connection"
        )

        print(
            "PASS: Durable payment, input and irreversible claim history preserved"
        )
