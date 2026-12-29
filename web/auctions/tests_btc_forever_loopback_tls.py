"""Actual disconnected TLS qualification with ephemeral certificates."""

import ipaddress
import json
import ssl
import tempfile
import time

from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread, enumerate as active_threads

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from django.test import SimpleTestCase, override_settings

from . import tests_btc_forever_loopback_transport as wire
from .btc_forever_loopback_tls import (
    LoopbackTLSRPCTransport,
    LoopbackTLSBTCPayTransport,
    LoopbackTLSSUITransport,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError

NOW = datetime.now(timezone.utc)

FLAGS = {
    **wire.FLAGS,
    "BTC_FOREVER_DISCONNECTED_TLS_ENABLED": True,
}

def name(common_name):
    return x509.Name([
        x509.NameAttribute(
            NameOID.COMMON_NAME,
            common_name,
        ),
    ])


def certificate_authority(common_name):
    key = ec.generate_private_key(
        ec.SECP256R1()
    )

    subject = name(common_name)

    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=1))
        .not_valid_after(NOW + timedelta(days=7))
        .add_extension(
            x509.BasicConstraints(
                ca=True,
                path_length=0,
            ),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    return key, certificate


def server_certificate(
    authority_key,
    authority_cert,
    *,
    valid_hostname=True,
    expired=False,
):
    key = ec.generate_private_key(
        ec.SECP256R1()
    )

    san = (
        x509.IPAddress(
            ipaddress.ip_address("127.0.0.1")
        )
        if valid_hostname
        else x509.DNSName("wrong.synthetic.invalid")
    )

    start = (
        NOW - timedelta(days=3)
        if expired
        else NOW - timedelta(days=1)
    )

    end = (
        NOW - timedelta(days=2)
        if expired
        else NOW + timedelta(days=1)
    )

    certificate = (
        x509.CertificateBuilder()
        .subject_name(name("Synthetic TLS server"))
        .issuer_name(authority_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(
            x509.BasicConstraints(
                ca=False,
                path_length=None,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([san]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH,
            ]),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(
            authority_key,
            hashes.SHA256(),
        )
    )

    return key, certificate


def pem(certificate):
    return certificate.public_bytes(
        serialization.Encoding.PEM
    )


def server_context(directory, key, certificate):
    directory.mkdir()

    certificate_path = directory / "server.pem"
    key_path = directory / "server-key.pem"

    certificate_path.write_bytes(
        pem(certificate)
    )

    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    key_path.chmod(0o600)

    context = ssl.SSLContext(
        ssl.PROTOCOL_TLS_SERVER
    )

    context.minimum_version = (
        ssl.TLSVersion.TLSv1_2
    )

    context.load_cert_chain(
        str(certificate_path),
        str(key_path),
    )

    return context


class SyntheticTLSServer(wire.LocalServer):

    def get_request(self):
        raw, address = super().get_request()

        self.connection_count += 1

        raw.settimeout(4)

        try:
            if self.handshake_gate is not None:
                self.handshake_gate.wait(timeout=5)

            if self.plaintext:
                raw.recv(4096)

                raw.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Length: 2\r\n"
                    b"Connection: close\r\n"
                    b"\r\n"
                    b"{}"
                )

                raise OSError(
                    "Synthetic plaintext-only endpoint"
                )

            if self.handshake_delay:
                time.sleep(self.handshake_delay)

            secured = self.tls_context.wrap_socket(
                raw,
                server_side=True,
            )

            return secured, address

        except OSError:
            raw.close()
            raise


@override_settings(**FLAGS)
class DisconnectedTLSTransportTests(SimpleTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.temporary = tempfile.TemporaryDirectory(
            prefix="fanz-disconnected-tls-"
        )

        cls.addClassCleanup(
            cls.temporary.cleanup
        )

        directory = Path(
            cls.temporary.name
        )

        ca_key, ca_cert = certificate_authority(
            "Disposable FANZ TLS qualification CA"
        )

        _, rogue_cert = certificate_authority(
            "Disposable untrusted TLS qualification CA"
        )

        cls.ca_pem = pem(ca_cert).decode("ascii")
        cls.rogue_pem = pem(rogue_cert).decode("ascii")

        cls.contexts = {}

        for label, options in (
            ("valid", {}),
            ("wrong-host", {"valid_hostname": False}),
            ("expired", {"expired": True}),
        ):
            key, certificate = server_certificate(
                ca_key,
                ca_cert,
                **options,
            )

            cls.contexts[label] = server_context(
                directory / label,
                key,
                certificate,
            )

    def start_server(
        self,
        *,
        certificate="valid",
        plaintext=False,
        handshake_gate=None,
        handshake_delay=0,
    ):
        server = SyntheticTLSServer(
            ("127.0.0.1", 0),
            wire.Handler,
        )

        server.tls_context = self.contexts[
            certificate
        ]

        server.plaintext = plaintext
        server.handshake_gate = handshake_gate
        server.handshake_delay = handshake_delay
        server.connection_count = 0
        server.records = []

        server.responder = self.rpc_response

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

        self.server = server
        self.port = server.server_address[1]

    def stop_server(self, server, thread):
        if server.handshake_gate is not None:
            server.handshake_gate.set()

        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())

    def rpc_response(self, request):
        return 200, {}, {
            "id": request["body"]["id"],
            "result": {"chain": "main"},
            "error": None,
        }

    def rpc(self, **options):
        arguments = {
            "port": self.port,
            "role": "publisher",
            "ca_pem": self.ca_pem,
        }

        arguments.update(options)

        return LoopbackTLSRPCTransport(
            **arguments
        )

    def call_rpc(self, transport=None, timeout=2):
        if transport is None:
            transport = self.rpc()

        return transport(
            method="getblockchaininfo",
            params=(),
            timeout_seconds=timeout,
        )

    def assert_deadline_workers_cleaned(self):
        self.assertFalse(
            any(
                thread.name
                == "btc-forever-loopback-deadline"
                and thread.is_alive()
                for thread in active_threads()
            )
        )

    def assert_certificate_rejected(
        self,
        certificate,
        ca_pem=None,
    ):
        self.start_server(
            certificate=certificate
        )

        transport = self.rpc(
            ca_pem=(
                self.ca_pem
                if ca_pem is None
                else ca_pem
            )
        )

        with self.assertRaisesRegex(
            ReadOnlyRuntimeError,
            "^Disconnected HTTP transport failed$",
        ):
            self.call_rpc(transport)

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assertEqual(
            self.server.records, []
        )

        self.assert_deadline_workers_cleaned()

    def slow_response(self, request, *, headers):
        payload = json.dumps({
            "id": request["body"]["id"],
            "result": {"chain": "main"},
            "error": None,
        }).encode("utf-8")

        base = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Connection: close\r\n"
        )

        length = (
            f"Content-Length: {len(payload)}"
            "\r\n\r\n"
        ).encode("ascii")

        if headers:
            parts = [base]

            parts.extend(
                f"X-Synthetic-{index}: value\r\n".encode()
                for index in range(14)
            )

            parts.extend([length, payload])

        else:
            parts = [base + length]

            parts.extend(
                payload[index:index + 4]
                for index in range(0, len(payload), 4)
            )

        return 200, {}, wire.SlowWire(
            parts,
            interval=0.22,
        )

    def test_valid_explicit_trust_and_rpc_correlation(self):
        self.start_server()

        self.assertEqual(
            self.call_rpc(
                self.rpc(
                    wallet="synthetic-publisher"
                )
            ),
            {"chain": "main"},
        )

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assertEqual(
            len(self.server.records), 1
        )

        request = self.server.records[0]

        self.assertEqual(
            request["path"],
            "/wallet/synthetic-publisher",
        )

        self.assertEqual(
            request["body"]["jsonrpc"], "1.0"
        )

        self.assertRegex(
            request["body"]["id"],
            r"^[0-9a-f]{32}$",
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Explicit trusted TLS RPC and numeric IP identity"
        )

    def test_all_readonly_transport_roles_over_tls(self):
        self.start_server()

        def respond(request):
            path = request["path"]
            body = request["body"]

            if path == (
                "/api/v1/stores/synthetic-store/"
                "invoices/synthetic-invoice"
            ):
                return 200, {}, {
                    "id": "synthetic-invoice",
                    "storeId": "synthetic-store",
                }

            if path == (
                "/api/v1/invoices/"
                "synthetic-invoice/payment-methods"
            ):
                return 200, {}, []

            if path == "/v1/payments/verify":
                return 200, {}, {
                    "checkpoint_verified": True,
                }

            return 200, {}, {
                "id": body["id"],
                "result": {"chain": "main"},
                "error": None,
            }

        self.server.responder = respond

        for role in ("publisher", "btc", "doge"):
            self.assertEqual(
                self.call_rpc(
                    self.rpc(role=role)
                ),
                {"chain": "main"},
            )

        provider = LoopbackTLSBTCPayTransport(
            port=self.port,
            store_id="synthetic-store",
            ca_pem=self.ca_pem,
        )

        invoice = provider(
            method="GET",
            path=(
                "/api/v1/stores/synthetic-store/"
                "invoices/synthetic-invoice"
            ),
            timeout_seconds=2,
        )

        self.assertEqual(
            invoice["id"],
            "synthetic-invoice",
        )

        self.assertEqual(
            provider(
                method="GET",
                path=(
                    "/api/v1/invoices/"
                    "synthetic-invoice/payment-methods"
                ),
                timeout_seconds=2,
            ),
            [],
        )

        sui = LoopbackTLSSUITransport(
            port=self.port,
            ca_pem=self.ca_pem,
        )

        self.assertEqual(
            sui(
                tx_digest="1" * 43,
                recipient_address="0x" + "a" * 64,
                minimum_amount_mist=1000000000,
                require_checkpoint=True,
                timeout_seconds=2,
            ),
            {"checkpoint_verified": True},
        )

        self.assertEqual(
            self.server.connection_count, 6
        )

        self.assertEqual(
            len(self.server.records), 6
        )

        records = self.server.records

        self.assertEqual(
            [record["method"] for record in records],
            ["POST", "POST", "POST", "GET", "GET", "POST"],
        )

        self.assertEqual(
            records[-1]["body"],
            {
                "tx_digest": "1" * 43,
                "recipient_address": "0x" + "a" * 64,
                "minimum_amount_mist": "1000000000",
                "require_checkpoint": True,
            },
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Publisher BTC DOGE BTCPay and SUI readonly TLS routes"
        )

    def test_unknown_certificate_authority_rejected(self):
        self.assert_certificate_rejected(
            "valid",
            self.rogue_pem,
        )

        print(
            "PASS: Application TLS rejects unknown certificate authority"
        )

    def test_wrong_certificate_identity_rejected(self):
        self.assert_certificate_rejected(
            "wrong-host"
        )

        print(
            "PASS: Application TLS rejects wrong certificate identity"
        )

    def test_expired_certificate_rejected(self):
        self.assert_certificate_rejected(
            "expired"
        )

        print(
            "PASS: Application TLS rejects expired certificate"
        )

    def test_plaintext_downgrade_never_attempted(self):
        self.start_server(
            plaintext=True
        )

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc()

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assertEqual(
            self.server.records, []
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Plaintext TLS downgrade and automatic reconnect prohibited"
        )

    def test_absolute_stalled_tls_handshake_deadline(self):
        gate = Event()

        self.start_server(
            handshake_gate=gate
        )

        started = time.monotonic()

        try:
            with self.assertRaises(
                ReadOnlyRuntimeError
            ):
                self.call_rpc(timeout=1)

        finally:
            gate.set()

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(
            elapsed, 0.7
        )

        self.assertLess(
            elapsed, 2.5
        )

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assertEqual(
            self.server.records, []
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Absolute stalled TLS handshake deadline enforced"
        )

    def test_tls_slow_drip_headers_deadline(self):
        self.start_server()

        self.server.responder = (
            lambda request:
                self.slow_response(
                    request, headers=True
                )
        )

        started = time.monotonic()

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(timeout=1)

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 2.5)

        self.assertEqual(
            len(self.server.records), 1
        )

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Absolute TLS slow-drip header deadline enforced"
        )

    def test_tls_slow_drip_body_deadline(self):
        self.start_server()

        self.server.responder = (
            lambda request:
                self.slow_response(
                    request, headers=False
                )
        )

        started = time.monotonic()

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(timeout=1)

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 2.5)

        self.assertEqual(
            len(self.server.records), 1
        )

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: Absolute TLS slow-drip body deadline enforced"
        )

    def test_tls_handshake_and_body_share_one_deadline(self):
        self.start_server(
            handshake_delay=1
        )

        self.server.responder = (
            lambda request:
                self.slow_response(
                    request, headers=False
                )
        )

        started = time.monotonic()

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(timeout=2)

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 1.7)
        self.assertLess(elapsed, 2.7)

        self.assertEqual(
            len(self.server.records), 1
        )

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: TLS handshake and HTTP response share one absolute deadline"
        )

    def test_tls_disabled_and_invalid_trust_before_connection(self):
        self.start_server()

        with self.settings(
            BTC_FOREVER_DISCONNECTED_TLS_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.rpc()

        transport = self.rpc()

        with self.settings(
            BTC_FOREVER_DISCONNECTED_TLS_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.call_rpc(transport)

        for trust in (
            None,
            "",
            "invalid trust data",
            (
                "-----BEGIN CERTIFICATE-----\n"
                "INVALID\n"
                "-----END CERTIFICATE-----"
            ),
        ):
            with self.subTest(trust_type=type(trust)):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.rpc(ca_pem=trust)

        self.assertEqual(
            self.server.connection_count, 0
        )

        self.assertEqual(
            self.server.records, []
        )

        print(
            "PASS: Disabled TLS and invalid explicit trust blocked before connection"
        )

    def test_tls_redirects_and_mutations_prohibited(self):
        self.start_server()

        transport = self.rpc()

        for method in (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "fundrawtransaction",
            "sendtoaddress",
            "lockunspent",
        ):
            with self.subTest(method=method):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    transport(
                        method=method,
                        params=(),
                        timeout_seconds=1,
                    )

        self.assertEqual(
            self.server.connection_count, 0
        )

        self.server.responder = lambda request: (
            302,
            {
                "Location":
                    "http://127.0.0.1:"
                    + str(self.port)
                    + "/forbidden-downgrade",
            },
            {},
        )

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(transport)

        self.assertEqual(
            self.server.connection_count, 1
        )

        self.assertEqual(
            len(self.server.records), 1
        )

        self.assert_deadline_workers_cleaned()

        print(
            "PASS: TLS redirects and mutating RPC methods prohibited"
        )

        print(
            "PASS: TLS deadline workers cleaned up without retry"
        )
