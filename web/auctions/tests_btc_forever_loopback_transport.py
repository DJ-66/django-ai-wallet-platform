"""Real local HTTP exchanges; no external server or real credentials."""

import json
import os
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread, enumerate as active_threads
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .btc_forever_loopback_transport import (
    LoopbackRPCTransport,
    LoopbackBTCPayTransport,
    LoopbackSUITransport,
    MAX_RESPONSE_BYTES,
)
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_readonly_runtime import (
    ReadOnlyRuntime,
    ReadOnlyRuntimeError,
)


FLAGS = {
    "BTC_FOREVER_ENABLED": True,
    "BTC_FOREVER_READONLY_RUNTIME_ENABLED": True,
    "BTC_FOREVER_DISCONNECTED_TRANSPORT_ENABLED": True,
    "BTCPAY_STORE_ID": "synthetic-store",
}


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True


class SlowWire:

    def __init__(self, parts, interval=0.22):
        self.parts = parts
        self.interval = interval


class Handler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.handle_request()

    def do_GET(self):
        self.handle_request()

    def handle_request(self):
        length = int(
            self.headers.get("Content-Length", "0")
        )

        raw = self.rfile.read(length) if length else b""

        body = json.loads(raw) if raw else None

        request = {
            "method": self.command,
            "path": self.path,
            "body": body,
            "authorization": self.headers.get("Authorization"),
        }

        self.server.records.append(request)

        status, headers, response = (
            self.server.responder(request)
        )

        if isinstance(response, SlowWire):
            try:
                for part in response.parts:
                    self.wfile.write(part)
                    self.wfile.flush()
                    time.sleep(response.interval)
            except OSError:
                pass

            return

        if not isinstance(response, bytes):
            response = json.dumps(response).encode("utf-8")

        try:
            self.send_response(status)

            self.send_header(
                "Content-Type",
                headers.get(
                    "Content-Type",
                    "application/json",
                ),
            )

            self.send_header(
                "Content-Length",
                headers.get(
                    "Content-Length",
                    str(len(response)),
                ),
            )

            for key, value in headers.items():
                if key not in {
                    "Content-Type",
                    "Content-Length",
                }:
                    self.send_header(key, value)

            self.end_headers()
            self.wfile.write(response)

        except (BrokenPipeError, ConnectionResetError):
            pass


@override_settings(**FLAGS)
class DisconnectedTransportTests(SimpleTestCase):

    def setUp(self):
        self.server = LocalServer(
            ("127.0.0.1", 0),
            Handler,
        )

        self.server.records = []
        self.server.responder = self.rpc_success

        self.port = self.server.server_address[1]

        self.thread = Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

        self.thread.start()

        self.addCleanup(self.cleanup_server)

    def cleanup_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def rpc_success(self, request):
        return 200, {}, {
            "id": request["body"]["id"],
            "result": {"chain": "main"},
            "error": None,
        }

    def rpc(self, role="publisher", **kwargs):
        return LoopbackRPCTransport(
            port=self.port,
            role=role,
            **kwargs,
        )

    def provider(self, **kwargs):
        return LoopbackBTCPayTransport(
            port=self.port,
            store_id="synthetic-store",
            **kwargs,
        )

    def sui(self, **kwargs):
        return LoopbackSUITransport(
            port=self.port,
            **kwargs,
        )

    def call_rpc(self, transport=None, method="getblockchaininfo"):
        if transport is None:
            transport = self.rpc()

        return transport(
            method=method,
            params=(),
            timeout_seconds=2,
        )

    @override_settings(
        BTC_FOREVER_DISCONNECTED_TRANSPORT_ENABLED=False
    )
    def test_disabled_transport_before_connection(self):
        with self.assertRaises(PublicationPreparationError):
            self.rpc()

        self.assertEqual(self.server.records, [])

        print("PASS: Disconnected transport disabled before connection")

    def test_invalid_port_and_wallet_scope_rejected(self):
        for port in (0, -1, 65536, True, "127.0.0.1"):
            with self.assertRaises(PublicationPreparationError):
                LoopbackRPCTransport(
                    port=port,
                    role="publisher",
                )

        for wallet in ("../wallet", "a/b", "wallet?query"):
            with self.assertRaises(PublicationPreparationError):
                self.rpc(wallet=wallet)

        with self.assertRaises(PublicationPreparationError):
            self.rpc(role="btc", wallet="publisher")

        self.assertEqual(self.server.records, [])

    def test_actual_rpc_serialization_and_wallet_scope(self):
        transport = self.rpc(wallet="synthetic-publisher")

        self.assertEqual(
            self.call_rpc(transport),
            {"chain": "main"},
        )

        self.assertEqual(len(self.server.records), 1)

        request = self.server.records[0]

        self.assertEqual(request["method"], "POST")

        self.assertEqual(
            request["path"],
            "/wallet/synthetic-publisher",
        )

        self.assertEqual(
            request["body"]["method"],
            "getblockchaininfo",
        )

        self.assertEqual(request["body"]["params"], [])

        self.assertEqual(
            request["body"]["jsonrpc"],
            "1.0",
        )

        self.assertRegex(
            request["body"]["id"],
            r"^[0-9a-f]{32}$",
        )

        print("PASS: Actual loopback JSON-RPC serialization and correlation")

    def test_mutating_rpc_never_transmitted(self):
        for role in ("publisher", "btc", "doge"):
            transport = self.rpc(role=role)

            for method in (
                "sendrawtransaction",
                "fundrawtransaction",
                "signrawtransactionwithwallet",
                "invalidateblock",
                "walletpassphrase",
                "importprivkey",
                "lockunspent",
            ):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.call_rpc(
                        transport,
                        method=method,
                    )

        self.assertEqual(self.server.records, [])

        print("PASS: Mutating RPC methods rejected at wire boundary")

    def test_payment_rpc_wallet_methods_rejected(self):
        for role in ("btc", "doge"):
            transport = self.rpc(role=role)

            with self.assertRaises(
                PublicationPreparationError
            ):
                self.call_rpc(
                    transport,
                    method="getwalletinfo",
                )

            self.assertEqual(
                self.call_rpc(transport),
                {"chain": "main"},
            )

        self.assertEqual(len(self.server.records), 2)

    def test_correlated_rpc_error_preserves_only_numeric_code(self):
        def missing(request):
            return 500, {}, {
                "id": request["body"]["id"],
                "result": None,
                "error": {
                    "code": -5,
                    "message": "private synthetic error data",
                },
            }

        self.server.responder = missing

        with self.assertRaises(BitcoinRPCError) as caught:
            self.call_rpc()

        self.assertEqual(caught.exception.code, -5)
        self.assertEqual(
            str(caught.exception),
            "Bitcoin RPC error: -5",
        )

        self.assertEqual(len(self.server.records), 1)

        print("PASS: Correlated RPC errors preserve sanitized numeric code")

    def test_wrong_response_id_rejected(self):
        self.server.responder = lambda request: (
            200,
            {},
            {
                "id": "wrong-id",
                "result": {"chain": "main"},
                "error": None,
            },
        )

        with self.assertRaises(PublicationPreparationError):
            self.call_rpc()

        self.assertEqual(len(self.server.records), 1)

    def test_exact_btcpay_invoice_and_payment_methods_wire_paths(self):
        def provider(request):
            if request["path"].endswith("/payment-methods"):
                return 200, {}, []

            return 200, {}, {
                "id": "synthetic-invoice",
                "storeId": "synthetic-store",
            }

        self.server.responder = provider

        runtime = ReadOnlyRuntime(
            publisher_transport=self.rpc(),
            btc_payment_transport=self.rpc(role="btc"),
            doge_payment_transport=self.rpc(role="doge"),
            btcpay_transport=self.provider(),
            sui_checkpoint_transport=self.sui(),
            store_id="synthetic-store",
            expected_wallet="synthetic-publisher",
        )

        runtime.invoice("synthetic-invoice")
        runtime.payment_methods("synthetic-invoice")

        self.assertEqual(
            [
                (item["method"], item["path"])
                for item in self.server.records
            ],
            [
                (
                    "GET",
                    "/api/v1/stores/synthetic-store/"
                    "invoices/synthetic-invoice",
                ),
                (
                    "GET",
                    "/api/v1/invoices/"
                    "synthetic-invoice/payment-methods",
                ),
            ],
        )

        print("PASS: Exact existing BTCPay routes verified over actual HTTP")

    def test_btcpay_arbitrary_paths_and_mutations_blocked(self):
        transport = self.provider()

        for method, path in (
            (
                "POST",
                "/api/v1/stores/synthetic-store/invoices/test",
            ),
            (
                "GET",
                "/api/v1/stores/foreign-store/invoices/test",
            ),
            ("GET", "http://example.invalid"),
            ("GET", "/api/v1/invoices/../payment-methods"),
            ("GET", "/api/v1/invoices/a/payment-methods?x=1"),
            ("GET", "/api/v1/invoices/a/refund"),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    transport(
                        method=method,
                        path=path,
                        timeout_seconds=2,
                    )

        self.assertEqual(self.server.records, [])

        print("PASS: Arbitrary BTCPay paths and mutation methods blocked")

    def test_sui_checkpoint_only_wire_payload(self):
        self.server.responder = lambda request: (
            200,
            {},
            {"verification": {"checkpoint_verified": True}},
        )

        transport = self.sui()

        transport(
            tx_digest="A" * 43,
            recipient_address="0x" + "a" * 64,
            minimum_amount_mist=1000000000,
            require_checkpoint=True,
            timeout_seconds=2,
        )

        request = self.server.records[0]

        self.assertEqual(request["method"], "POST")
        self.assertEqual(
            request["path"],
            "/v1/payments/verify",
        )

        self.assertEqual(
            request["body"],
            {
                "tx_digest": "A" * 43,
                "recipient_address": "0x" + "a" * 64,
                "minimum_amount_mist": "1000000000",
                "require_checkpoint": True,
            },
        )

        print("PASS: SUI checkpoint verification-only wire contract")

    def test_sui_missing_checkpoint_requirement_blocked(self):
        with self.assertRaises(PublicationPreparationError):
            self.sui()(
                tx_digest="A" * 43,
                recipient_address="0x" + "a" * 64,
                minimum_amount_mist=1000000000,
                require_checkpoint=False,
                timeout_seconds=2,
            )

        self.assertEqual(self.server.records, [])

    def test_redirect_not_followed(self):
        self.server.responder = lambda request: (
            302,
            {
                "Location": (
                    f"http://127.0.0.1:{self.port}/unexpected"
                ),
            },
            b"",
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call_rpc()

        self.assertEqual(len(self.server.records), 1)

        print("PASS: HTTP redirects never followed")

    def test_malformed_duplicate_and_nonfinite_json_rejected(self):
        for payload in (
            b"not-json",
            b'{"id":"a","id":"b"}',
            b'{"amount":NaN}',
            b"\xff",
        ):
            with self.subTest(payload=payload):
                self.server.responder = (
                    lambda request, data=payload:
                        (200, {}, data)
                )

                with self.assertRaises(ReadOnlyRuntimeError):
                    self.call_rpc()

        self.assertEqual(len(self.server.records), 4)

        print("PASS: Malformed and ambiguous JSON rejected")

    def test_oversized_response_rejected(self):
        self.server.responder = lambda request: (
            200,
            {
                "Content-Length": str(
                    MAX_RESPONSE_BYTES + 1
                ),
            },
            b"",
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call_rpc()

        self.assertEqual(len(self.server.records), 1)

        print("PASS: Oversized HTTP response rejected")

    def test_actual_read_timeout_without_retry(self):
        def slow(request):
            time.sleep(1.5)

            return self.rpc_success(request)

        self.server.responder = slow

        started = time.monotonic()

        with self.assertRaises(ReadOnlyRuntimeError):
            self.rpc()(
                method="getblockchaininfo",
                params=(),
                timeout_seconds=1,
            )

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 5.0)

        self.assertEqual(len(self.server.records), 1)

        print("PASS: Actual socket read inactivity timeout enforced")
        print("PASS: Timed-out request never automatically retried")

    def test_environment_proxy_ignored_and_auth_error_sanitized(self):
        token = "synthetic-test-authorization"

        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "ALL_PROXY": "http://127.0.0.1:1",
                "http_proxy": "http://127.0.0.1:1",
                "https_proxy": "http://127.0.0.1:1",
                "NO_PROXY": "",
                "no_proxy": "",
            },
        ):
            transport = self.rpc(
                authorization=token,
            )

            self.assertEqual(
                self.call_rpc(transport),
                {"chain": "main"},
            )

            self.server.responder = lambda request: (
                401,
                {},
                {"error": token},
            )

            with self.assertRaises(
                ReadOnlyRuntimeError
            ) as caught:
                self.call_rpc(transport)

        self.assertNotIn(
            token,
            str(caught.exception),
        )

        self.assertEqual(len(self.server.records), 2)

        self.assertEqual(
            self.server.records[0]["authorization"],
            token,
        )

        print("PASS: Environment proxies ignored")
        print("PASS: Authorization material excluded from transport errors")


    def test_absolute_deadline_interrupts_slow_drip_headers(self):
        def slow_headers(request):
            payload = json.dumps({
                "id": request["body"]["id"],
                "result": {"chain": "main"},
                "error": None,
            }).encode("utf-8")

            parts = [
                b"HTTP/1.1 200 OK\r\n",
                b"Content-Type: application/json\r\n",
                b"Connection: close\r\n",
            ]

            parts.extend(
                f"X-Synthetic-{index}: value\r\n".encode()
                for index in range(8)
            )

            parts.append(
                (
                    f"Content-Length: {len(payload)}"
                    "\r\n\r\n"
                ).encode()
            )

            parts.append(payload)

            return 200, {}, SlowWire(parts)

        self.server.responder = slow_headers

        started = time.monotonic()

        with self.assertRaises(ReadOnlyRuntimeError):
            self.rpc()(
                method="getblockchaininfo",
                params=(),
                timeout_seconds=1,
            )

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 2.5)
        self.assertEqual(len(self.server.records), 1)

        print("PASS: Absolute deadline interrupts slow-drip HTTP headers")

    def test_absolute_deadline_interrupts_slow_drip_response_body(self):
        def slow_body(request):
            payload = json.dumps({
                "id": request["body"]["id"],
                "result": {"chain": "main"},
                "error": None,
            }).encode("utf-8")

            header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json\r\n"
                "Connection: close\r\n"
                f"Content-Length: {len(payload)}\r\n"
                "\r\n"
            ).encode()

            parts = [header]

            parts.extend(
                payload[index:index + 5]
                for index in range(0, len(payload), 5)
            )

            return 200, {}, SlowWire(parts)

        self.server.responder = slow_body

        started = time.monotonic()

        with self.assertRaises(ReadOnlyRuntimeError):
            self.rpc()(
                method="getblockchaininfo",
                params=(),
                timeout_seconds=1,
            )

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 2.5)
        self.assertEqual(len(self.server.records), 1)

        print("PASS: Absolute deadline interrupts slow-drip HTTP body")

    def test_deadline_failure_allows_only_new_explicit_request(self):
        def slow(request):
            time.sleep(1.5)
            return self.rpc_success(request)

        transport = self.rpc()

        self.server.responder = slow

        with self.assertRaises(ReadOnlyRuntimeError):
            transport(
                method="getblockchaininfo",
                params=(),
                timeout_seconds=1,
            )

        self.assertEqual(len(self.server.records), 1)

        self.server.responder = self.rpc_success

        self.assertEqual(
            self.call_rpc(transport),
            {"chain": "main"},
        )

        self.assertEqual(len(self.server.records), 2)

        first, second = self.server.records

        self.assertNotEqual(
            first["body"]["id"],
            second["body"]["id"],
        )

        self.assertFalse(
            any(
                thread.name == "btc-forever-loopback-deadline"
                and thread.is_alive()
                for thread in active_threads()
            )
        )

        print("PASS: Deadline failure never retries previous request")
        print("PASS: New explicit request receives independent correlation ID")
        print("PASS: Deadline worker cleaned up after failure")

    def test_successful_response_cancels_deadline_worker(self):
        self.assertEqual(
            self.call_rpc(),
            {"chain": "main"},
        )

        self.assertEqual(len(self.server.records), 1)

        self.assertFalse(
            any(
                thread.name == "btc-forever-loopback-deadline"
                and thread.is_alive()
                for thread in active_threads()
            )
        )

        print("PASS: Successful HTTP request cancels deadline worker")

    def test_invalid_deadline_rejected_before_connection(self):
        transport = self.rpc()

        for timeout in (0, -1, 31, True, "1"):
            with self.subTest(timeout=timeout):
                with self.assertRaises(PublicationPreparationError):
                    transport(
                        method="getblockchaininfo",
                        params=(),
                        timeout_seconds=timeout,
                    )

        self.assertEqual(self.server.records, [])

        print("PASS: Invalid deadline rejected before connection")
