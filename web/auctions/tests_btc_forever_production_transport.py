import copy
import json
import time

from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)
from django.test import SimpleTestCase, override_settings

from . import btc_forever_production_transport as mod
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError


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
    BTCPAY_URL="http://10.253.0.14:8080",
    BTCPAY_STORE_ID="synthetic-store",
    BTCPAY_API_KEY="synthetic-test-token",
    FANZ_SUI_URL="http://10.253.0.15:8080",
    FANZ_SUI_API_TOKEN="synthetic-sui-token",
    BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=
        "https://payments.example.test",
    BTC_FOREVER_SUI_RECIPIENT_ADDRESS="0x" + "a" * 64,
    BTC_FOREVER_PUBLISHER_WALLET="synthetic-wallet",
    BTC_FOREVER_FEE_SATS=500,
    BTC_FOREVER_MAX_FEE_SATS=1000,
    BTC_FOREVER_MAX_FEE_RATE_SAT_VB=10,
    BTC_FOREVER_MIN_INPUT_CONFIRMATIONS=1,
    BTC_FOREVER_MIN_CHANGE_SATS=1000,
    BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS=2,
    BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS=600,
)
class ProductionTransportTests(SimpleTestCase):

    def setUp(self):
        self.key = Ed25519PrivateKey.generate()

        self.public_key = self.key.public_key().public_bytes(
            Encoding.Raw,
            PublicFormat.Raw,
        )

        self.revision = 1

        self.bindings = {
            role: {
                "hostname": f"10.253.0.{index}",
                "ipv4": f"10.253.0.{index}",
                "port": 8080,
                "scheme": "http",
            }
            for index, role in enumerate(mod.ROLES, 11)
        }

        self.document = {
            "schema": 1,
            "purpose": mod.PURPOSE,
            "revision": 1,
            "valid_from": int(time.time()) - 60,
            "expires_at": int(time.time()) + 3600,
            "bindings": copy.deepcopy(self.bindings),
            "wallet": "synthetic-wallet",
            "store_id": "synthetic-store",
            "sui_recipient": "0x" + "a" * 64,
        }

    def approval(self, *, document=None, signature=None):
        raw = json.dumps(
            document or self.document,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()

        return mod.ProductionApproval(
            manifest_bytes=raw,
            signature=(
                self.key.sign(raw)
                if signature is None else signature
            ),
            trusted_public_key=self.public_key,
            trusted_revision_reader=lambda: self.revision,
            requested_bindings=self.bindings,
        )

    def factory(self):
        return mod.build_production_runtime(
            approval=self.approval(),
            rpc_authorizations={
                role: "Basic synthetic"
                for role in ("publisher", "btc", "doge")
            },
            ca_by_role={
                role: None for role in mod.ROLES
            },
        )

    def test_factory_constructs_without_network(self):
        with patch(
            "socket.socket.connect",
            side_effect=AssertionError("Network access prohibited"),
        ):
            result = self.factory()

        self.assertIsInstance(
            result.runtime, mod.ReadOnlyRuntime
        )

    @override_settings(
        BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED=False
    )
    def test_production_gate_default_closed(self):
        with self.assertRaises(PublicationPreparationError):
            self.factory()

    def test_invalid_signature_rejected(self):
        with self.assertRaises(ReadOnlyRuntimeError):
            self.approval(signature=b"x" * 64).verify()

    def test_lab_approval_scope_rejected(self):
        self.document["purpose"] = "disconnected-lab"

        with self.assertRaises(ReadOnlyRuntimeError):
            self.approval().verify()

    def test_expired_approval_rejected(self):
        self.document["expires_at"] = int(time.time()) - 1

        with self.assertRaises(ReadOnlyRuntimeError):
            self.approval().verify()

    def test_changed_trusted_revision_rejected(self):
        approved = self.approval()
        self.revision = 2

        with self.assertRaises(ReadOnlyRuntimeError):
            approved.verify()

    def test_public_plaintext_rejected(self):
        item = {
            "hostname": "192.0.2.12",
            "ipv4": "192.0.2.12",
            "port": 8080,
            "scheme": "http",
        }

        self.bindings["btc"] = item
        self.document["bindings"]["btc"] = item

        with self.assertRaises(ReadOnlyRuntimeError):
            self.approval().verify()

    def test_duplicate_chain_destination_rejected(self):
        item = dict(self.bindings["publisher"])

        self.bindings["btc"] = item
        self.document["bindings"]["btc"] = item

        with self.assertRaises(ReadOnlyRuntimeError):
            self.approval().verify()

    def test_payment_rpc_cannot_submit(self):
        runtime = self.factory().runtime

        with patch.object(mod.ProductionHTTP, "_request") as wire:

            with self.assertRaises(PublicationPreparationError):
                runtime.payment_rpc(
                    "BTC-CHAIN", "sendrawtransaction", "00"
                )

            wire.assert_not_called()

    def test_submission_requires_independent_gate(self):
        runtime = self.factory()

        with patch.object(mod.ProductionHTTP, "_request") as wire:

            with self.assertRaises(PublicationPreparationError):
                runtime.publisher_rpc("sendrawtransaction", "00")

            wire.assert_not_called()

    def test_funding_requires_independent_gate(self):
        runtime = self.factory()

        with patch.object(mod.ProductionHTTP, "_request") as wire:

            with self.assertRaises(PublicationPreparationError):
                runtime.publisher_rpc(
                    "signrawtransactionwithwallet", "00"
                )

            wire.assert_not_called()

    def test_readonly_rpc_correlates_response(self):
        runtime = self.factory().runtime

        def fake_request(*args, **kwargs):
            return 200, {
                "id": kwargs["payload"]["id"],
                "result": "synthetic-result",
                "error": None,
            }

        with patch.object(
            mod.ProductionHTTP,
            "_request",
            side_effect=fake_request,
        ) as wire:

            self.assertEqual(
                runtime.payment_rpc(
                    "BTC-CHAIN", "getblockhash", 0
                ),
                "synthetic-result",
            )

            wire.assert_called_once()

    @override_settings(
        BTCPAY_URL="http://10.253.0.99:8080"
    )
    def test_foreign_provider_origin_rejected(self):
        with self.assertRaises(ReadOnlyRuntimeError):
            self.factory()

    def test_foreign_sui_recipient_rejected(self):
        runtime = self.factory().runtime

        with patch.object(mod.ProductionHTTP, "_request") as wire:

            with self.assertRaises(ReadOnlyRuntimeError):
                runtime.checkpoint(
                    tx_digest="A" * 43,
                    recipient_address="0x" + "b" * 64,
                    minimum_amount_mist=1000,
                    require_checkpoint=True,
                )

            wire.assert_not_called()
