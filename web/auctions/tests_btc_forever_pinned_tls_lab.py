"""Pinned TLS integration on the disposable qualification network.

Servers bind only to the application container's own assigned
qualification IPv4 address. No external destination is contacted.
"""

import ipaddress
import json
import os
import socket
import tempfile
import time

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from django.test import SimpleTestCase, override_settings

from . import tests_btc_forever_loopback_tls as tls
from . import tests_btc_forever_loopback_transport as wire

from .btc_forever_endpoint_policy import (
    ROLES,
    ReadOnlyEndpointPolicy,
)
from .btc_forever_pinned_tls_lab import (
    QUALIFICATION_NETWORK,
    PinnedTLSLabRPCTransport,
    PinnedTLSLabBTCPayTransport,
    PinnedTLSLabSUITransport,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError


FLAGS = {
    **tls.FLAGS,
    "BTC_FOREVER_ENDPOINT_POLICY_ENABLED": True,
    "BTC_FOREVER_PINNED_TLS_LAB_ENABLED": True,
}


def qualification_address():
    # Read the Docker-provided local hostname mapping.
    # No DNS resolution or network route discovery is performed.
    hostname = socket.gethostname()

    addresses = set()

    for line in Path("/etc/hosts").read_text().splitlines():
        fields = line.split("#", 1)[0].split()

        if len(fields) < 2:
            continue

        if hostname not in fields[1:]:
            continue

        try:
            address = ipaddress.IPv4Address(
                fields[0]
            )

        except ValueError:
            continue

        if address in QUALIFICATION_NETWORK:
            addresses.add(str(address))

    assert len(addresses) == 1, addresses

    return addresses.pop()


def dns_certificate(ca_key, ca_cert, hostname):
    key = ec.generate_private_key(
        ec.SECP256R1()
    )

    now = datetime.now(timezone.utc)

    certificate = (
        x509.CertificateBuilder()
        .subject_name(tls.name(hostname))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(
                ca=False,
                path_length=None,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName(hostname),
            ]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH,
            ]),
            critical=False,
        )
        .sign(
            ca_key,
            hashes.SHA256(),
        )
    )

    return key, certificate


class AuthorityRecordingHandler(wire.Handler):

    def handle_request(self):
        self.server.authorities.append(
            self.headers.get("Host")
        )

        super().handle_request()


@override_settings(**FLAGS)
class PinnedTLSLabIntegrationTests(SimpleTestCase):

    def setUp(self):
        self.address = qualification_address()

        self.temporary = tempfile.TemporaryDirectory(
            prefix="fanz-pinned-tls-lab-"
        )

        self.addCleanup(
            self.temporary.cleanup
        )

        directory = Path(
            self.temporary.name
        )

        self.ca_key, self.ca_cert = (
            tls.certificate_authority(
                "Disposable pinned TLS qualification CA"
            )
        )

        self.ca_pem = tls.pem(
            self.ca_cert
        ).decode("ascii")

        _, rogue = tls.certificate_authority(
            "Disposable untrusted qualification CA"
        )

        self.rogue_pem = tls.pem(
            rogue
        ).decode("ascii")

        self.servers = {}
        self.bindings = {}

        for role in ROLES:
            hostname = (
                role + ".synthetic.invalid"
            )

            key, certificate = dns_certificate(
                self.ca_key,
                self.ca_cert,
                hostname,
            )

            context = tls.server_context(
                directory / role,
                key,
                certificate,
            )

            server = tls.SyntheticTLSServer(
                (self.address, 0),
                AuthorityRecordingHandler,
            )

            server.tls_context = context
            server.plaintext = False
            server.handshake_gate = None
            server.handshake_delay = 0
            server.connection_count = 0
            server.records = []
            server.authorities = []

            server.responder = (
                lambda request, role=role:
                    self.respond(role, request)
            )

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

            self.bindings[role] = {
                "hostname": hostname,
                "ipv4": self.address,
                "port": server.server_address[1],
            }

        self.policy = ReadOnlyEndpointPolicy(
            approved_bindings=deepcopy(self.bindings),
            requested_bindings=deepcopy(self.bindings),
        )

    def stop_server(self, server, thread):
        if server.handshake_gate is not None:
            server.handshake_gate.set()

        server.shutdown()
        server.server_close()

        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())

    def respond(self, role, request):
        if role in {"publisher", "btc", "doge"}:
            return 200, {}, {
                "id": request["body"]["id"],
                "result": {
                    "chain": "main",
                    "synthetic_role": role,
                },
                "error": None,
            }

        if role == "btcpay":
            return 200, {}, {
                "id": "synthetic-invoice",
                "storeId": "synthetic-store",
            }

        return 200, {}, {
            "checkpoint_verified": True,
        }

    def rpc(self, role="publisher", **overrides):
        options = {
            "endpoint_policy": self.policy,
            "role": role,
            "ca_pem": self.ca_pem,
        }

        options.update(overrides)

        return PinnedTLSLabRPCTransport(
            **options
        )

    def call_rpc(
        self,
        transport=None,
        timeout=2,
    ):
        if transport is None:
            transport = self.rpc()

        return transport(
            method="getblockchaininfo",
            params=(),
            timeout_seconds=timeout,
        )

    def counts(self):
        return {
            role: server.connection_count
            for role, server
            in self.servers.items()
        }

    def test_actual_pinned_ipv4_and_tls_hostname(self):
        result = self.call_rpc(
            self.rpc(
                wallet="synthetic-publisher"
            )
        )

        self.assertEqual(
            result["synthetic_role"],
            "publisher",
        )

        server = self.servers["publisher"]

        self.assertEqual(
            server.connection_count, 1
        )

        self.assertEqual(
            server.records[0]["path"],
            "/wallet/synthetic-publisher",
        )

        self.assertEqual(
            server.authorities,
            [
                self.bindings["publisher"]["hostname"]
                + ":"
                + str(
                    self.bindings["publisher"]["port"]
                )
            ],
        )

        print(
            "PASS: Actual approved IPv4 pin and TLS hostname used"
        )

        print(
            "PASS: HTTP authority remains the approved TLS identity"
        )

    def test_all_five_policy_bound_readonly_roles(self):
        for role in ("publisher", "btc", "doge"):
            self.assertEqual(
                self.call_rpc(
                    self.rpc(role)
                )["synthetic_role"],
                role,
            )

        provider = PinnedTLSLabBTCPayTransport(
            endpoint_policy=self.policy,
            store_id="synthetic-store",
            ca_pem=self.ca_pem,
        )

        self.assertEqual(
            provider(
                method="GET",
                path=(
                    "/api/v1/stores/synthetic-store/"
                    "invoices/synthetic-invoice"
                ),
                timeout_seconds=2,
            )["id"],
            "synthetic-invoice",
        )

        sui = PinnedTLSLabSUITransport(
            endpoint_policy=self.policy,
            ca_pem=self.ca_pem,
        )

        self.assertTrue(
            sui(
                tx_digest="1" * 43,
                recipient_address="0x" + "a" * 64,
                minimum_amount_mist=1000000000,
                require_checkpoint=True,
                timeout_seconds=2,
            )["checkpoint_verified"]
        )

        self.assertEqual(
            self.counts(),
            {role: 1 for role in ROLES},
        )

        print(
            "PASS: All five approved roles use distinct pinned TLS destinations"
        )

    def test_no_dns_proxy_or_default_socket_dial(self):
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError(
                "Unexpected DNS resolution"
            ),
        ) as dns, patch(
            "socket.create_connection",
            side_effect=AssertionError(
                "Unexpected default dial"
            ),
        ) as default_dial, patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://synthetic.invalid:9",
                "HTTPS_PROXY": "http://synthetic.invalid:9",
            },
        ):
            self.assertEqual(
                self.call_rpc()["chain"],
                "main",
            )

            dns.assert_not_called()
            default_dial.assert_not_called()

        print(
            "PASS: Pinned TLS connection bypasses DNS and proxy discovery"
        )

    def test_disabled_lab_gate_blocks_connection(self):
        transport = self.rpc()

        with self.settings(
            BTC_FOREVER_PINNED_TLS_LAB_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.rpc()

            with self.assertRaises(
                PublicationPreparationError
            ):
                self.call_rpc(transport)

        self.assertEqual(
            self.counts(),
            {role: 0 for role in ROLES},
        )

        print(
            "PASS: Independent pinned TLS lab gate blocks all connections"
        )

    def test_endpoint_policy_gate_rechecked_before_dial(self):
        transport = self.rpc()

        with self.settings(
            BTC_FOREVER_ENDPOINT_POLICY_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.call_rpc(transport)

        self.assertEqual(
            self.counts(),
            {role: 0 for role in ROLES},
        )

        print(
            "PASS: Endpoint policy emergency disable blocks pinned dial"
        )

    def test_destination_outside_lab_network_rejected(self):
        bindings = deepcopy(self.bindings)

        bindings["publisher"]["ipv4"] = (
            "192.0.2.10"
        )

        policy = ReadOnlyEndpointPolicy(
            approved_bindings=bindings,
            requested_bindings=deepcopy(bindings),
        )

        with self.assertRaisesRegex(
            PublicationPreparationError,
            "^Endpoint outside qualification network$",
        ):
            self.rpc(
                endpoint_policy=policy
            )

        self.assertEqual(
            self.counts(),
            {role: 0 for role in ROLES},
        )

        print(
            "PASS: Non-lab approved destinations remain unreachable"
        )

    def test_wrong_tls_hostname_rejected_before_http(self):
        self.servers["publisher"].tls_context = (
            self.servers["btc"].tls_context
        )

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc()

        self.assertEqual(
            self.servers["publisher"].connection_count,
            1,
        )

        self.assertEqual(
            self.servers["publisher"].records,
            [],
        )

        print(
            "PASS: Correct numeric pin cannot bypass TLS hostname verification"
        )

    def test_untrusted_certificate_rejected_before_http(self):
        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(
                self.rpc(
                    ca_pem=self.rogue_pem
                )
            )

        self.assertEqual(
            self.servers["publisher"].connection_count,
            1,
        )

        self.assertEqual(
            self.servers["publisher"].records,
            [],
        )

        print(
            "PASS: Pinned endpoint still requires explicit certificate trust"
        )

    def test_role_mismatch_and_mutation_blocked_before_connection(self):
        with self.assertRaises(
            PublicationPreparationError
        ):
            self.rpc(role="btcpay")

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
            self.counts(),
            {role: 0 for role in ROLES},
        )

        print(
            "PASS: Pinned role mismatch and mutation requests blocked before connection"
        )

    def test_redirect_never_changes_approved_destination(self):
        publisher = self.servers["publisher"]

        publisher.responder = lambda request: (
            302,
            {
                "Location": (
                    "https://btc.synthetic.invalid:"
                    + str(
                        self.bindings["btc"]["port"]
                    )
                    + "/"
                ),
            },
            {},
        )

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc()

        self.assertEqual(
            publisher.connection_count, 1
        )

        self.assertEqual(
            self.servers["btc"].connection_count,
            0,
        )

        print(
            "PASS: Redirect cannot change approved pinned destination"
        )

    def test_pinned_tls_handshake_deadline_never_retries(self):
        server = self.servers["publisher"]

        gate = Event()

        server.handshake_gate = gate

        started = time.monotonic()

        try:
            with self.assertRaises(
                ReadOnlyRuntimeError
            ):
                self.call_rpc(timeout=1)

        finally:
            gate.set()

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 3.0)

        self.assertEqual(
            server.connection_count, 1
        )

        self.assertEqual(
            server.records, []
        )

        print(
            "PASS: Pinned TLS handshake deadline prevents retry and fallback"
        )

    def test_pinned_tls_slow_body_absolute_deadline(self):
        server = self.servers["publisher"]

        def slow(request):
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
            ).encode("ascii")

            parts = [header]

            parts.extend(
                payload[index:index + 4]
                for index in range(0, len(payload), 4)
            )

            return 200, {}, wire.SlowWire(
                parts,
                interval=0.22,
            )

        server.responder = slow

        started = time.monotonic()

        with self.assertRaises(
            ReadOnlyRuntimeError
        ):
            self.call_rpc(timeout=1)

        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.7)
        self.assertLess(elapsed, 3.0)

        self.assertEqual(
            server.connection_count, 1
        )

        self.assertEqual(
            len(server.records), 1
        )

        print(
            "PASS: Pinned TLS slow response obeys absolute deadline"
        )
