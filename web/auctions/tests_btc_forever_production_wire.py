"""BF-COM-08B.3: real sockets, synthetic providers only."""

import copy
import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import time

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from . import btc_forever_production_transport as mod
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError
from .btc_forever_publication_transport import BitcoinRPCError


RECIPIENT = "0x" + "a" * 64
WALLET = "synthetic-wallet"
STORE = "synthetic-store"

TLS_ROLES = {"publisher", "btc", "btcpay"}


def json_reply(value, status=200, headers=None):
    return (
        status,
        json.dumps(value, allow_nan=False).encode(),
        headers or {},
    )


def rpc_reply(request, result="synthetic-result", error=None, status=200):
    return json_reply({
        "id": request["json"]["id"],
        "result": result,
        "error": error,
    }, status=status)


class SyntheticHandler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        pass

    def handle_request(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b""

            request = {
                "method": self.command,
                "path": self.path,
                "host": self.headers.get("Host"),
                "authorization": self.headers.get("Authorization"),
                "json": json.loads(raw) if raw else None,
            }

            self.server.records.append(request)

            result = self.server.plan(request)

            if result is None:
                self.close_connection = True
                return

            status, body, extras = result

            headers = {
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Connection": "close",
            }
            headers.update(extras)

            self.send_response(status)

            for key, value in headers.items():
                if value is not None:
                    self.send_header(key, value)

            self.end_headers()
            self.wfile.write(body)

        except (OSError, ssl.SSLError):
            pass

        finally:
            self.close_connection = True

    do_GET = handle_request
    do_POST = handle_request


class SyntheticServer(ThreadingHTTPServer):

    daemon_threads = True

    def __init__(self, address, role, tls_context=None):
        self.role = role
        self.tls_context = tls_context
        self.accepts = 0
        self.records = []
        self.plan = self.default_plan

        super().__init__(address, SyntheticHandler)

    def get_request(self):
        conn, address = super().get_request()
        self.accepts += 1

        if self.tls_context is not None:
            try:
                conn.settimeout(3)
                conn = self.tls_context.wrap_socket(
                    conn, server_side=True
                )
            except BaseException:
                conn.close()
                raise

        return conn, address

    def default_plan(self, request):
        if self.role in {"publisher", "btc", "doge"}:
            return rpc_reply(request, result=self.role)

        if self.role == "btcpay":
            return json_reply({
                "id": "invoice-1",
                "storeId": STORE,
            })

        return json_reply({"synthetic": True})


def make_ca(name):
    key = ec.generate_private_key(ec.SECP256R1())

    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, name)
    ])

    now = datetime.now(timezone.utc)

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=0),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    return key, cert


def make_tls_context(directory):
    ca_key, ca = make_ca("Synthetic wire test CA")
    _, foreign_ca = make_ca("Untrusted synthetic CA")

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)

    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([
            x509.NameAttribute(
                NameOID.COMMON_NAME, "btc.wire.test"
            )
        ]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName(f"{role}.wire.test")
                for role in sorted(TLS_ROLES)
            ]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH
            ]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    cert_path = directory / "server.pem"
    key_path = directory / "synthetic-key.pem"

    cert_path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
    )

    fd = os.open(
        key_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )

    with os.fdopen(fd, "wb") as stream:
        stream.write(key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2

    context.load_cert_chain(
        str(cert_path), str(key_path)
    )

    return (
        context,
        ca.public_bytes(
            serialization.Encoding.PEM
        ).decode(),
        foreign_ca.public_bytes(
            serialization.Encoding.PEM
        ).decode(),
    )


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_ENDPOINT_POLICY_ENABLED=True,
    BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_MAINNET_FUNDING_ENABLED=False,
    BTC_FOREVER_MAINNET_SUBMISSION_ENABLED=False,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTCPAY_STORE_ID=STORE,
    BTCPAY_API_KEY="synthetic-test-token",
    FANZ_SUI_API_TOKEN="synthetic-sui-token",
    BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=
        "https://payments.example.test",
    BTC_FOREVER_SUI_RECIPIENT_ADDRESS=RECIPIENT,
    BTC_FOREVER_PUBLISHER_WALLET=WALLET,
    BTC_FOREVER_FEE_SATS=500,
    BTC_FOREVER_MAX_FEE_SATS=1000,
    BTC_FOREVER_MAX_FEE_RATE_SAT_VB=10,
    BTC_FOREVER_MIN_INPUT_CONFIRMATIONS=1,
    BTC_FOREVER_MIN_CHANGE_SATS=1000,
    BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS=2,
    BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS=600,
)
class ProductionWireTests(SimpleTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # Fail closed unless inside the qualification network.
        network = ipaddress.IPv4Network("10.253.0.0/16")

        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(
                socket.gethostname(),
                None,
                socket.AF_INET,
                socket.SOCK_STREAM,
            )
            if ipaddress.IPv4Address(item[4][0]) in network
        }

        if len(addresses) != 1:
            raise RuntimeError(
                "STOP: expected one private qualification IPv4"
            )

        routes = Path("/proc/net/route").read_text().splitlines()

        if any(
            len(row.split()) > 2
            and row.split()[1] == "00000000"
            for row in routes[1:]
        ):
            raise RuntimeError(
                "STOP: unexpected IPv4 default route"
            )

        cls.ip = next(iter(addresses))

        print(
            "PASS: private qualification IPv4; "
            "no IPv4 default route",
            flush=True,
        )

        temporary = tempfile.TemporaryDirectory(
            prefix="synthetic-wire-"
        )
        cls.addClassCleanup(temporary.cleanup)

        (
            tls_context,
            cls.ca,
            cls.foreign_ca,
        ) = make_tls_context(Path(temporary.name))

        cls.servers = {}
        cls.bindings = {}

        for role in mod.ROLES:

            server = SyntheticServer(
                (cls.ip, 0),
                role,
                tls_context if role in TLS_ROLES else None,
            )

            thread = Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
            )
            thread.start()

            def cleanup(s=server, t=thread):
                s.shutdown()
                s.server_close()
                t.join(timeout=3)

            cls.addClassCleanup(cleanup)

            cls.servers[role] = server

            cls.bindings[role] = {
                "hostname": f"{role}.wire.test",
                "ipv4": cls.ip,
                "port": server.server_address[1],
                "scheme": "https" if role in TLS_ROLES else "http",
            }

    def setUp(self):
        for server in self.servers.values():
            server.records.clear()
            server.accepts = 0
            server.plan = server.default_plan

        self.key = Ed25519PrivateKey.generate()
        self.revision = 1

        def origin(role):
            item = self.bindings[role]
            return (
                f'{item["scheme"]}://'
                f'{item["hostname"]}:{item["port"]}'
            )

        configured = override_settings(
            BTCPAY_URL=origin("btcpay"),
            FANZ_SUI_URL=origin("sui"),
        )

        configured.enable()
        self.addCleanup(configured.disable)

    def approval(self, bindings=None, purpose=None):
        bindings = copy.deepcopy(
            self.bindings if bindings is None else bindings
        )

        now = int(time.time())

        raw = json.dumps({
            "schema": 1,
            "purpose": purpose or mod.PURPOSE,
            "revision": self.revision,
            "valid_from": now - 30,
            "expires_at": now + 600,
            "bindings": bindings,
            "wallet": WALLET,
            "store_id": STORE,
            "sui_recipient": RECIPIENT,
        }, sort_keys=True).encode()

        return mod.ProductionApproval(
            manifest_bytes=raw,
            signature=self.key.sign(raw),
            trusted_public_key=self.key.public_key().public_bytes(
                serialization.Encoding.Raw,
                serialization.PublicFormat.Raw,
            ),
            trusted_revision_reader=lambda: self.revision,
            requested_bindings=bindings,
        )

    def factory(self):
        return mod.build_production_runtime(
            approval=self.approval(),
            rpc_authorizations={
                role: "Basic synthetic-" + role
                for role in ("publisher", "btc", "doge")
            },
            ca_by_role={
                role: self.ca if role in TLS_ROLES else None
                for role in mod.ROLES
            },
            timeout_seconds=2,
        )

    def rpc(self, role="btc", *, bindings=None, ca=None, write=False):
        return mod.ProductionRPC(
            approval=self.approval(bindings),
            role=role,
            authorization="Basic synthetic-" + role,
            ca_pem=(
                ca or self.ca
                if role in TLS_ROLES else None
            ),
            wallet=WALLET if role == "publisher" else None,
            publisher_write=write,
        )

    def btcpay(self):
        return mod.ProductionBTCPay(
            approval=self.approval(),
            role="btcpay",
            authorization="token synthetic-test-token",
            ca_pem=self.ca,
        )

    def sui(self):
        return mod.ProductionSUI(
            approval=self.approval(),
            role="sui",
            authorization="Bearer synthetic-sui-token",
        )

    def call(self, client, method="getblockhash", params=(0,), timeout=2):
        return client(
            method=method,
            params=params,
            timeout_seconds=timeout,
        )

    def counts(self):
        return {
            role: server.accepts
            for role, server in self.servers.items()
        }

    def test_factory_opens_no_socket(self):
        before = self.counts()
        self.factory()
        self.assertEqual(self.counts(), before)

    def test_numeric_pin_and_real_tls_without_dns_or_proxy(self):
        client = self.rpc()

        proxy = (
            "http://" + self.ip + ":"
            + str(self.bindings["doge"]["port"])
        )

        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS forbidden"),
        ), patch.dict(os.environ, {
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
            "ALL_PROXY": proxy,
            "NO_PROXY": "",
        }):
            self.assertEqual(self.call(client), "btc")

        request = self.servers["btc"].records[0]

        self.assertEqual(
            request["host"],
            "btc.wire.test:" + str(self.bindings["btc"]["port"]),
        )

        self.assertEqual(request["method"], "POST")
        self.assertEqual(self.servers["btc"].accepts, 1)
        self.assertEqual(self.servers["doge"].accepts, 0)

    def test_all_chain_roles_are_separate_on_wire(self):
        runtime = self.factory().runtime

        self.assertEqual(
            runtime.publisher_rpc("getblockhash", 0),
            "publisher",
        )

        self.assertEqual(
            runtime.payment_rpc("BTC-CHAIN", "getblockhash", 0),
            "btc",
        )

        self.assertEqual(
            runtime.payment_rpc("DOGE-CHAIN", "getblockhash", 0),
            "doge",
        )

        ids = set()

        for role in ("publisher", "btc", "doge"):
            server = self.servers[role]

            self.assertEqual(server.accepts, 1)
            self.assertEqual(len(server.records), 1)

            record = server.records[0]

            self.assertEqual(
                record["path"],
                "/wallet/" + WALLET if role == "publisher" else "/",
            )

            self.assertEqual(
                record["authorization"],
                "Basic synthetic-" + role,
            )

            self.assertEqual(record["json"]["method"], "getblockhash")
            self.assertEqual(record["json"]["params"], [0])
            self.assertEqual(record["json"]["jsonrpc"], "1.0")

            ids.add(record["json"]["id"])

        self.assertEqual(len(ids), 3)

    def test_untrusted_ca_rejected_without_fallback(self):
        client = self.rpc(ca=self.foreign_ca)

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(client)

        self.assertEqual(self.servers["btc"].accepts, 1)
        self.assertEqual(self.servers["btc"].records, [])
        self.assertEqual(sum(self.counts().values()), 1)

    def test_wrong_tls_hostname_rejected_without_fallback(self):
        bindings = copy.deepcopy(self.bindings)
        bindings["btc"]["hostname"] = "foreign.wire.test"

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(self.rpc(bindings=bindings))

        self.assertEqual(self.servers["btc"].accepts, 1)
        self.assertEqual(self.servers["btc"].records, [])
        self.assertEqual(sum(self.counts().values()), 1)

    def test_redirect_rejected_without_second_request(self):
        target = (
            "http://" + self.ip + ":"
            + str(self.bindings["doge"]["port"]) + "/"
        )

        self.servers["btc"].plan = lambda request: json_reply(
            {}, 302, {"Location": target}
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(self.rpc())

        self.assertEqual(self.servers["btc"].accepts, 1)
        self.assertEqual(self.servers["doge"].accepts, 0)

    def test_rpc_id_mismatch_rejected(self):
        self.servers["btc"].plan = lambda request: json_reply({
            "id": "foreign-request",
            "result": "synthetic",
            "error": None,
        })

        with self.assertRaises(PublicationPreparationError):
            self.call(self.rpc())

        self.assertEqual(self.servers["btc"].accepts, 1)

    def test_numeric_rpc_error_preserved(self):
        self.servers["btc"].plan = lambda request: rpc_reply(
            request,
            result=None,
            error={"code": -5, "message": "synthetic"},
            status=500,
        )

        with self.assertRaises(BitcoinRPCError) as caught:
            self.call(self.rpc())

        self.assertEqual(caught.exception.code, -5)

    def test_invalid_rpc_error_codes_rejected(self):
        client = self.rpc()

        for value in ("-5", True, -5.5, 2**31, -(2**31)-1):
            with self.subTest(value=value):

                self.servers["btc"].plan = (
                    lambda request, code=value: rpc_reply(
                        request,
                        result=None,
                        error={"code": code},
                        status=500,
                    )
                )

                with self.assertRaises(PublicationPreparationError):
                    self.call(client)

        self.assertEqual(self.servers["btc"].accepts, 5)

    def test_non_success_http_status_cannot_return_rpc_success(self):
        self.servers["btc"].plan = lambda request: rpc_reply(
            request,
            result="synthetic",
            status=500,
        )

        with self.assertRaises(PublicationPreparationError):
            self.call(self.rpc())

    def test_duplicate_json_properties_rejected(self):
        self.servers["btc"].plan = lambda request: (
            200, b'{"id":"x","id":"y","result":1,"error":null}', {}
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(self.rpc())

    def test_nonfinite_json_numbers_rejected(self):
        client = self.rpc()

        for value in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(value=value):

                self.servers["btc"].plan = (
                    lambda request, v=value: (
                        200,
                        b'{"value":' + v + b"}",
                        {},
                    )
                )

                with self.assertRaises(ReadOnlyRuntimeError):
                    self.call(client)

    def test_oversized_declared_response_rejected(self):
        self.servers["btcpay"].plan = lambda request: (
            200,
            b"{}",
            {"Content-Length": str(mod.MAX_RESPONSE_BYTES + 1)},
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.btcpay()(
                method="GET",
                path="/api/v1/stores/" + STORE + "/invoices/invoice-1",
                timeout_seconds=2,
            )

    def test_oversized_undeclared_response_rejected(self):
        self.servers["btcpay"].plan = lambda request: (
            200,
            b'"' + b"x" * mod.MAX_RESPONSE_BYTES + b'"',
            {"Content-Length": None},
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.btcpay()(
                method="GET",
                path="/api/v1/stores/" + STORE + "/invoices/invoice-1",
                timeout_seconds=5,
            )

    def test_incomplete_body_rejected(self):
        self.servers["btc"].plan = lambda request: (
            200,
            b"{}",
            {"Content-Length": "100"},
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(self.rpc())

    def test_compressed_response_rejected(self):
        self.servers["btc"].plan = lambda request: (
            200,
            b"{}",
            {"Content-Encoding": "gzip"},
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(self.rpc())

    def test_plaintext_and_tls_response_deadlines(self):
        def delayed(request):
            time.sleep(1.7)
            return rpc_reply(request)

        for role in ("doge", "btc"):
            with self.subTest(role=role):
                self.servers[role].plan = delayed

                start = time.monotonic()

                with self.assertRaises(ReadOnlyRuntimeError):
                    self.call(self.rpc(role), timeout=1)

                elapsed = time.monotonic() - start

                self.assertLess(elapsed, 3.0)
                self.assertEqual(self.servers[role].accepts, 1)

    def test_transport_gate_blocks_existing_client(self):
        client = self.rpc()
        before = self.counts()

        with override_settings(
            BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED=False
        ):
            with self.assertRaises(PublicationPreparationError):
                self.call(client)

        self.assertEqual(self.counts(), before)

    def test_revision_revocation_blocks_existing_client(self):
        client = self.rpc()
        before = self.counts()

        self.revision += 1

        with self.assertRaises(ReadOnlyRuntimeError):
            self.call(client)

        self.assertEqual(self.counts(), before)

    def test_lab_purpose_cannot_authorize_production_transport(self):
        before = self.counts()

        approval = self.approval(
            purpose="disconnected-lab"
        )

        with self.assertRaises(ReadOnlyRuntimeError):
            mod.ProductionRPC(
                approval=approval,
                role="btc",
                authorization="Basic synthetic",
                ca_pem=self.ca,
            )

        self.assertEqual(self.counts(), before)

    def test_lab_flags_and_checkout_remain_off(self):
        directory = Path(__file__).resolve().parent
        names = set()

        for source in directory.glob("btc_forever_*.py"):
            content = source.read_text()

            for name in re.findall(
                r"\bBTC_FOREVER_[A-Z0-9_]+_ENABLED\b",
                content,
            ):
                if any(word in name for word in (
                    "LAB",
                    "DISCONNECTED",
                    "READONLY_HTTP",
                    "HTTP_TRANSPORT",
                )):
                    if "PRODUCTION" not in name:
                        names.add(name)

        self.assertTrue(
            names,
            "No lab-specific gates discovered; inspect source contract",
        )

        for name in sorted(names):
            with self.subTest(gate=name):
                self.assertIs(getattr(settings, name, False), False)

        self.assertIs(settings.BTC_FOREVER_CHECKOUT_ENABLED, False)

        runtime = self.factory().runtime
        self.assertEqual(
            runtime.payment_rpc("BTC-CHAIN", "getblockhash", 0),
            "btc",
        )

        for name in names:
            self.assertIs(getattr(settings, name, False), False)

    def test_payment_and_observer_cannot_submit(self):
        before = self.counts()

        for role in ("btc", "doge", "publisher"):
            with self.subTest(role=role):
                with self.assertRaises(PublicationPreparationError):
                    self.call(
                        self.rpc(role),
                        method="sendrawtransaction",
                        params=("00",),
                    )

        self.assertEqual(self.counts(), before)

    def test_funding_and_submission_gates_are_independent(self):
        client = self.rpc("publisher", write=True)
        before = self.counts()

        for method in (
            "signrawtransactionwithwallet",
            "sendrawtransaction",
        ):
            with self.assertRaises(PublicationPreparationError):
                self.call(client, method, ("00",))

        self.assertEqual(self.counts(), before)

        with override_settings(
            BTC_FOREVER_MAINNET_FUNDING_ENABLED=True
        ):
            self.assertEqual(
                self.call(
                    client,
                    "signrawtransactionwithwallet",
                    ("00",),
                ),
                "publisher",
            )

            with self.assertRaises(PublicationPreparationError):
                self.call(client, "sendrawtransaction", ("00",))

        self.assertEqual(self.servers["publisher"].accepts, 1)

    def test_worker_and_publication_gates_block_execution(self):
        client = self.rpc("publisher", write=True)
        before = self.counts()

        for gate in (
            "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
        ):
            with self.subTest(gate=gate):
                with override_settings(**{
                    gate: False,
                    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED": True,
                }):
                    with self.assertRaises(PublicationPreparationError):
                        self.call(
                            client,
                            "sendrawtransaction",
                            ("00",),
                        )

        self.assertEqual(self.counts(), before)

    def test_ambiguous_synthetic_submission_is_never_retried(self):
        client = self.rpc("publisher", write=True)

        # Synthetic listener accepts the request, then disconnects.
        # No Bitcoin node, wallet or valid transaction exists.
        self.servers["publisher"].plan = lambda request: None

        with override_settings(
            BTC_FOREVER_MAINNET_SUBMISSION_ENABLED=True
        ):
            with self.assertRaises(ReadOnlyRuntimeError):
                self.call(
                    client,
                    "sendrawtransaction",
                    ("00",),
                )

        server = self.servers["publisher"]

        self.assertEqual(server.accepts, 1)
        self.assertEqual(len(server.records), 1)
        self.assertEqual(
            server.records[0]["json"]["params"],
            ["00"],
        )
        self.assertEqual(sum(self.counts().values()), 1)

    def test_btcpay_get_routes_and_store_binding(self):
        client = self.btcpay()

        valid_paths = [
            "/api/v1/stores/" + STORE + "/invoices/invoice-1",
            "/api/v1/invoices/invoice-1/payment-methods",
        ]

        for path in valid_paths:
            client(
                method="GET",
                path=path,
                timeout_seconds=2,
            )

        before = self.counts()

        for method, path in (
            ("POST", valid_paths[0]),
            ("GET", "/api/v1/stores/foreign/invoices/invoice-1"),
            ("GET", valid_paths[0] + "?foreign=1"),
            ("GET", "/api/v1/wallets"),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(PublicationPreparationError):
                    client(
                        method=method,
                        path=path,
                        timeout_seconds=2,
                    )

        self.assertEqual(self.counts(), before)

        records = self.servers["btcpay"].records
        self.assertEqual(len(records), 2)

        for record, path in zip(records, valid_paths):
            self.assertEqual(record["path"], path)
            self.assertEqual(record["method"], "GET")
            self.assertEqual(
                record["authorization"],
                "token synthetic-test-token",
            )

    def test_sui_recipient_and_checkpoint_binding(self):
        client = self.sui()

        args = {
            "tx_digest": "A" * 43,
            "recipient_address": RECIPIENT,
            "minimum_amount_mist": 1000,
            "require_checkpoint": True,
            "timeout_seconds": 2,
        }

        self.assertEqual(client(**args), {"synthetic": True})

        request = self.servers["sui"].records[0]

        self.assertEqual(request["path"], "/v1/payments/verify")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(
            request["authorization"],
            "Bearer synthetic-sui-token",
        )
        self.assertEqual(request["json"]["recipient_address"], RECIPIENT)
        self.assertEqual(request["json"]["minimum_amount_mist"], "1000")
        self.assertIs(request["json"]["require_checkpoint"], True)

        before = self.counts()

        for changes in (
            {"recipient_address": "0x" + "b" * 64},
            {"require_checkpoint": False},
            {"minimum_amount_mist": 0},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(PublicationPreparationError):
                    client(**{**args, **changes})

        self.assertEqual(self.counts(), before)
