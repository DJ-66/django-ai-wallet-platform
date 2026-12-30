"""Offline qualification for secure filesystem provisioning."""

import base64
import copy
import json
import os
import socket
import tempfile
import time

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.x509.oid import NameOID

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from . import btc_forever_production_transport as transport
from . import btc_forever_production_provisioning as mod
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError


WALLET = "synthetic-wallet"
STORE = "synthetic-store"
RECIPIENT = "0x" + "a" * 64


def synthetic_ca():
    key = ec.generate_private_key(ec.SECP256R1())

    name = x509.Name([
        x509.NameAttribute(
            NameOID.COMMON_NAME,
            "Synthetic provisioning test CA",
        )
    ])

    now = datetime.now(timezone.utc)

    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(
                ca=True,
                path_length=0,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_ENDPOINT_POLICY_ENABLED=True,
    BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=False,
    BTC_FOREVER_PUBLICATION_ENABLED=False,
    BTC_FOREVER_MAINNET_FUNDING_ENABLED=False,
    BTC_FOREVER_MAINNET_SUBMISSION_ENABLED=False,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTCPAY_URL="http://10.253.0.14:8080",
    BTCPAY_STORE_ID=STORE,
    BTCPAY_API_KEY="synthetic-test-token",
    FANZ_SUI_URL="http://10.253.0.15:8080",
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
class ProductionProvisioningTests(SimpleTestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory(
            prefix="synthetic-provisioning-"
        )

        self.addCleanup(temp.cleanup)

        self.root = Path(temp.name)
        self.trust = self.root / "trust"
        self.bundle = self.root / "bundle"

        self.trust.mkdir(mode=0o700)
        self.bundle.mkdir(mode=0o700)

        self.uid = os.getuid()
        self.gid = os.getgid()

        self.key = Ed25519PrivateKey.generate()

        self.public_key = self.key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )

        self.bindings = {
            role: {
                "hostname": f"10.253.0.{index}",
                "ipv4": f"10.253.0.{index}",
                "port": 8080,
                "scheme": "http",
            }
            for index, role in enumerate(
                transport.ROLES, 11
            )
        }

        now = int(time.time())

        self.document = {
            "schema": 1,
            "purpose": transport.PURPOSE,
            "revision": 1,
            "valid_from": now - 60,
            "expires_at": now + 600,
            "bindings": copy.deepcopy(self.bindings),
            "wallet": WALLET,
            "store_id": STORE,
            "sui_recipient": RECIPIENT,
        }

        self.write(
            self.trust / "approval-public-key.raw",
            self.public_key,
        )

        self.write(
            self.trust / "revision.txt",
            b"1\n",
        )

        self.write_bindings()
        self.sign_manifest()

        for role in mod.RPC_ROLES:
            self.write(
                self.bundle / (role + ".rpc-auth"),
                b"Basic " + base64.b64encode(
                    b"synthetic-user:synthetic-password"
                ),
            )

        # These tests are completely offline. A socket connect or
        # hostname lookup is an unconditional qualification failure.
        self.connect = patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError(
                "Network access forbidden"
            ),
        )

        self.dns = patch(
            "socket.getaddrinfo",
            side_effect=AssertionError(
                "DNS access forbidden"
            ),
        )

        self.connect_mock = self.connect.start()
        self.dns_mock = self.dns.start()

        self.addCleanup(self.connect.stop)
        self.addCleanup(self.dns.stop)

        self.addCleanup(
            self.connect_mock.assert_not_called
        )

        self.addCleanup(
            self.dns_mock.assert_not_called
        )

    def write(self, path, value, mode=0o600):
        temporary = path.with_name(path.name + ".new")

        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            mode,
        )

        with os.fdopen(fd, "wb") as stream:
            stream.write(value)

        temporary.chmod(mode)
        os.replace(temporary, path)

    def write_bindings(self):
        self.write(
            self.trust / "bindings.json",
            json.dumps(
                self.bindings,
                sort_keys=True,
            ).encode(),
        )

    def sign_manifest(self):
        raw = json.dumps(
            self.document,
            sort_keys=True,
        ).encode()

        self.write(
            self.bundle / "approval.json",
            raw,
        )

        self.write(
            self.bundle / "approval.sig",
            self.key.sign(raw),
        )

    def build(self, **changes):
        arguments = {
            "trust_directory": str(self.trust),
            "bundle_directory": str(self.bundle),
            "trust_uid": self.uid,
            "trust_gid": self.gid,
            "bundle_uid": self.uid,
            "bundle_gid": self.gid,
        }

        arguments.update(changes)

        return mod._build_file_provisioned_runtime(
            **arguments
        )

    def rejected(self, **changes):
        with self.assertRaises(
            mod.ProductionProvisioningError
        ) as caught:
            self.build(**changes)

        self.assertEqual(
            str(caught.exception),
            "Production provisioning rejected",
        )

    def assert_revoked(self, runtime):
        with self.assertRaises(ReadOnlyRuntimeError):
            runtime.runtime.payment_rpc(
                "BTC-CHAIN",
                "getblockhash",
                0,
            )

    def enable_synthetic_tls(self):
        self.bindings["btc"]["scheme"] = "https"

        self.document["bindings"] = copy.deepcopy(
            self.bindings
        )

        self.write_bindings()
        self.sign_manifest()

        self.write(
            self.trust / "btc.ca.pem",
            synthetic_ca(),
        )

    def test_valid_provisioning_constructs_without_network(self):
        result = self.build()

        self.assertIsInstance(
            result,
            transport.ProductionRuntime,
        )

    def test_public_loader_requires_root_owned_trust(self):
        self.assertNotEqual(
            self.uid,
            0,
            "Expected non-root qualification runner",
        )

        with self.assertRaises(
            mod.ProductionProvisioningError
        ):
            mod.build_file_provisioned_runtime(
                trust_directory=str(self.trust),
                bundle_directory=str(self.bundle),
                trust_gid=self.gid,
                bundle_uid=self.uid,
                bundle_gid=self.gid,
            )

    def test_explicit_owner_mismatch_rejected(self):
        self.rejected(trust_uid=self.uid + 1)
        self.rejected(bundle_uid=self.uid + 1)

    def test_explicit_group_mismatch_rejected(self):
        self.rejected(trust_gid=self.gid + 1)
        self.rejected(bundle_gid=self.gid + 1)

    def test_group_writable_trust_directory_rejected(self):
        self.trust.chmod(0o770)
        self.rejected()

    def test_world_accessible_bundle_rejected(self):
        self.bundle.chmod(0o755)
        self.rejected()

    def test_world_readable_rpc_credentials_rejected(self):
        path = self.bundle / "btc.rpc-auth"
        path.chmod(0o644)
        self.rejected()

    def test_group_writable_trusted_revision_rejected(self):
        path = self.trust / "revision.txt"
        path.chmod(0o660)
        self.rejected()

    def test_explicit_group_read_mode_supported(self):
        self.trust.chmod(0o750)

        for path in self.trust.iterdir():
            path.chmod(0o640)

        self.assertIsInstance(
            self.build(),
            transport.ProductionRuntime,
        )

    def test_symlinked_trust_directory_rejected(self):
        alias = self.root / "trust-alias"
        alias.symlink_to(
            self.trust,
            target_is_directory=True,
        )

        self.rejected(trust_directory=str(alias))

    def test_symlinked_ancestor_rejected(self):
        alias = self.root.parent / (
            self.root.name + "-alias"
        )

        alias.symlink_to(
            self.root,
            target_is_directory=True,
        )

        self.addCleanup(alias.unlink)

        self.rejected(
            trust_directory=str(alias / "trust")
        )

    def test_symlinked_credentials_rejected(self):
        path = self.bundle / "btc.rpc-auth"
        path.unlink()

        path.symlink_to(
            self.bundle / "doge.rpc-auth"
        )

        self.rejected()

    def test_hardlinked_credentials_rejected(self):
        path = self.bundle / "btc.rpc-auth"

        os.link(
            path,
            self.bundle / "linked-credential",
        )

        self.rejected()

    def test_nonregular_file_rejected_without_blocking(self):
        path = self.bundle / "approval.sig"
        path.unlink()

        os.mkfifo(path, mode=0o600)

        self.rejected()

    def test_nested_provisioning_directories_rejected(self):
        child = self.trust / "nested-bundle"
        child.mkdir(mode=0o700)

        self.rejected(bundle_directory=str(child))

    def test_relative_trust_path_rejected(self):
        self.rejected(trust_directory="trust")

    def test_missing_credential_rejected(self):
        (self.bundle / "btc.rpc-auth").unlink()
        self.rejected()

    def test_invalid_basic_credential_rejected(self):
        path = self.bundle / "btc.rpc-auth"

        for value in (
            b"Bearer synthetic",
            b"Basic invalid-base64!",
            b"Basic " + base64.b64encode(b"missing-colon"),
            b"Basic " + base64.b64encode(b"user:"),
            b"Basic " + base64.b64encode(b"user:pass\n"),
        ):
            with self.subTest(value=value):
                self.write(path, value)
                self.rejected()

    def test_oversized_manifest_rejected(self):
        self.write(
            self.bundle / "approval.json",
            b"x" * (
                transport.MAX_APPROVAL_BYTES + 1
            ),
        )

        self.rejected()

    def test_invalid_signature_rejected(self):
        self.write(
            self.bundle / "approval.sig",
            b"x" * 64,
        )

        self.rejected()

    def test_trusted_key_length_rejected(self):
        self.write(
            self.trust / "approval-public-key.raw",
            b"x" * 31,
        )

        self.rejected()

    def test_invalid_revision_syntax_rejected(self):
        for value in (
            b"0",
            b"-1",
            b"01",
            b"1.0",
            b"1\n2",
            b"9223372036854775808",
        ):
            with self.subTest(value=value):
                self.write(
                    self.trust / "revision.txt",
                    value,
                )
                self.rejected()

    def test_duplicate_trusted_json_properties_rejected(self):
        self.write(
            self.trust / "bindings.json",
            b'{"btc":{},"btc":{}}',
        )

        self.rejected()

    def test_manifest_cannot_override_independent_bindings(self):
        self.document["bindings"]["btc"] = {
            "hostname": "10.253.0.99",
            "ipv4": "10.253.0.99",
            "port": 8080,
            "scheme": "http",
        }

        self.sign_manifest()
        self.rejected()

    def test_expired_manifest_rejected(self):
        self.document["expires_at"] = int(time.time()) - 1
        self.sign_manifest()
        self.rejected()

    def test_lab_manifest_rejected(self):
        self.document["purpose"] = "disconnected-lab"
        self.sign_manifest()
        self.rejected()

    def test_manifest_wallet_identity_mismatch_rejected(self):
        self.document["wallet"] = "foreign-wallet"
        self.sign_manifest()
        self.rejected()

    def test_tls_uses_independently_trusted_ca(self):
        self.enable_synthetic_tls()

        self.assertIsInstance(
            self.build(),
            transport.ProductionRuntime,
        )

    def test_missing_tls_ca_rejected(self):
        self.enable_synthetic_tls()
        (self.trust / "btc.ca.pem").unlink()
        self.rejected()

    def test_invalid_tls_ca_rejected(self):
        self.enable_synthetic_tls()

        self.write(
            self.trust / "btc.ca.pem",
            b"not-a-certificate",
        )

        self.rejected()

    def test_unexpected_plaintext_ca_rejected(self):
        self.write(
            self.trust / "doge.ca.pem",
            synthetic_ca(),
        )

        self.rejected()

    def test_operator_bundle_cannot_supply_missing_trusted_ca(self):
        self.enable_synthetic_tls()

        os.replace(
            self.trust / "btc.ca.pem",
            self.bundle / "btc.ca.pem",
        )

        self.rejected()

    def test_revision_change_revokes_existing_runtime(self):
        runtime = self.build()

        self.write(
            self.trust / "revision.txt",
            b"2\n",
        )

        self.assert_revoked(runtime)

    def test_key_rotation_revokes_existing_runtime(self):
        runtime = self.build()

        replacement = Ed25519PrivateKey.generate()

        self.write(
            self.trust / "approval-public-key.raw",
            replacement.public_key().public_bytes(
                serialization.Encoding.Raw,
                serialization.PublicFormat.Raw,
            ),
        )

        self.assert_revoked(runtime)

    def test_binding_change_revokes_existing_runtime(self):
        runtime = self.build()

        self.bindings["btc"]["port"] = 9090
        self.write_bindings()

        self.assert_revoked(runtime)

    def test_ca_rotation_revokes_existing_runtime(self):
        self.enable_synthetic_tls()
        runtime = self.build()

        self.write(
            self.trust / "btc.ca.pem",
            synthetic_ca(),
        )

        self.assert_revoked(runtime)

    def test_removed_trusted_revision_revokes_existing_runtime(self):
        runtime = self.build()

        (self.trust / "revision.txt").unlink()

        self.assert_revoked(runtime)

    def test_trust_directory_replacement_revokes_existing_runtime(self):
        runtime = self.build()

        original = self.root / "original-trust"
        self.trust.rename(original)
        self.trust.mkdir(mode=0o700)

        for path in original.iterdir():
            self.write(
                self.trust / path.name,
                path.read_bytes(),
            )

        self.assert_revoked(runtime)

    def test_disabled_transport_gate_rejects_loader(self):
        with override_settings(
            BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED=False
        ):
            self.rejected()

    def test_checkout_and_execution_gates_remain_disabled(self):
        runtime = self.build()

        for name in (
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_MAINNET_FUNDING_ENABLED",
            "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED",
        ):
            self.assertIs(getattr(settings, name), False)

        with self.assertRaises(
            PublicationPreparationError
        ):
            runtime.publisher_rpc(
                "sendrawtransaction",
                "00",
            )

    def test_errors_do_not_disclose_credential_contents(self):
        self.write(
            self.bundle / "btc.rpc-auth",
            b"invalid-sensitive-synthetic-marker",
        )

        self.rejected()
