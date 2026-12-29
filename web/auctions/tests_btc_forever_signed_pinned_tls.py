import copy

from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

from django.test import SimpleTestCase, override_settings

from . import btc_forever_signed_endpoint_approval as approval
from . import btc_forever_signed_pinned_tls as boundary


NOW = 1800000000

FLAGS = {
    "BTC_FOREVER_ENABLED": True,
    "BTC_FOREVER_READONLY_RUNTIME_ENABLED": True,
    "BTC_FOREVER_ENDPOINT_POLICY_ENABLED": True,
    "BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED": True,
    "BTC_FOREVER_PINNED_TLS_LAB_ENABLED": True,
    "BTC_FOREVER_DISCONNECTED_TLS_ENABLED": True,
    "BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED": True,
}


@override_settings(**FLAGS)
class SignedPinnedTLSBoundaryTests(SimpleTestCase):

    def setUp(self):
        self.key = Ed25519PrivateKey.generate()

        self.public_key = self.key.public_key().public_bytes(
            Encoding.Raw,
            PublicFormat.Raw,
        )

        self.bindings = {
            role: {
                "hostname": f"{role}.boundary.synthetic.invalid",
                "ipv4": f"10.253.241.{index}",
                "port": 19500 + index,
            }

            for index, role in enumerate(
                sorted(approval.ROLES),
                start=1,
            )
        }

        self.manifest = {
            "schema": 1,
            "purpose": approval.PURPOSE,
            "scope": approval.SCOPE,
            "revision": 7,
            "valid_from": NOW - 60,
            "expires_at": NOW + 600,
            "bindings": copy.deepcopy(self.bindings),
        }

        self.raw = approval.canonical_manifest_bytes(
            self.manifest
        )

        self.signature = self.key.sign(self.raw)

        self.revision_reader = Mock(return_value=7)

        self.clock = patch.object(
            approval.time,
            "time",
            return_value=NOW,
        ).start()

        self.addCleanup(patch.stopall)

        self.factories = {}

        for name in (
            "PinnedTLSLabRPCTransport",
            "PinnedTLSLabBTCPayTransport",
            "PinnedTLSLabSUITransport",
        ):
            factory = patch.object(
                boundary,
                name,
            ).start()

            factory.return_value.return_value = {
                "synthetic": "verified",
            }

            self.factories[name] = factory

    def transport(self, role="publisher", **overrides):
        options = {
            "role": role,
            "manifest_bytes": self.raw,
            "signature": self.signature,
            "trusted_public_key": self.public_key,
            "trusted_revision_reader": self.revision_reader,
            "requested_bindings": self.bindings,
            "ca_pem": "synthetic-trust-fixture",
        }

        if role == "publisher":
            options["wallet"] = "synthetic-publisher"

        elif role == "btcpay":
            options["store_id"] = "synthetic-store"

        options.update(overrides)

        return boundary.SignedPinnedTLSLabTransport(
            **options
        )

    def request(self, transport):
        return transport("synthetic-read", 17, timeout_seconds=2)

    def no_factories(self):
        for factory in self.factories.values():
            factory.assert_not_called()

    def rejected(self, transport):
        with self.assertRaises(
            boundary.SignedPinnedTLSBoundaryError
        ) as caught:

            self.request(transport)

        self.assertEqual(
            str(caught.exception),
            "Signed pinned TLS lab request rejected",
        )

    def test_all_five_roles_use_fresh_exact_approved_policy(self):
        names = {
            "publisher": "PinnedTLSLabRPCTransport",
            "btc": "PinnedTLSLabRPCTransport",
            "doge": "PinnedTLSLabRPCTransport",
            "btcpay": "PinnedTLSLabBTCPayTransport",
            "sui": "PinnedTLSLabSUITransport",
        }

        for role, name in names.items():
            transport = self.transport(role)

            self.assertEqual(
                self.request(transport),
                {"synthetic": "verified"},
            )

            factory = self.factories[name]
            options = factory.call_args.kwargs

            endpoint = options["endpoint_policy"].resolve(role)

            self.assertEqual(
                endpoint.ipv4,
                self.bindings[role]["ipv4"],
            )

            self.assertEqual(
                endpoint.hostname,
                self.bindings[role]["hostname"],
            )

            self.assertEqual(
                endpoint.port,
                self.bindings[role]["port"],
            )

            factory.return_value.assert_called_with(
                "synthetic-read",
                17,
                timeout_seconds=2,
            )

        self.assertEqual(self.revision_reader.call_count, 10)

        print("PASS: All five signed roles route through freshly verified exact policies")

    def test_all_independent_gates_fail_before_revision_reader(self):
        transport = self.transport()

        for flag in FLAGS:
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    self.rejected(transport)

        self.revision_reader.assert_not_called()
        self.no_factories()

        print("PASS: Every signed transport gate blocks before trusted revision access")

    def test_revoked_revision_blocks_next_request_without_dial(self):
        transport = self.transport()

        self.request(transport)

        factory = self.factories["PinnedTLSLabRPCTransport"]

        self.revision_reader.return_value = 8

        self.rejected(transport)

        self.assertEqual(factory.call_count, 1)
        self.assertEqual(factory.return_value.call_count, 1)

        print("PASS: Changed trusted revision blocks subsequent transport construction")

    def test_expiry_blocks_next_request_without_cached_policy(self):
        transport = self.transport()

        self.request(transport)

        self.clock.return_value = self.manifest["expires_at"]

        self.rejected(transport)

        factory = self.factories["PinnedTLSLabRPCTransport"]

        self.assertEqual(factory.call_count, 1)
        self.assertEqual(factory.return_value.call_count, 1)

        print("PASS: Expired approval cannot reuse a previously successful transport policy")

    def test_expiry_during_request_discards_response_without_retry(self):
        transport = self.transport()

        factory = self.factories["PinnedTLSLabRPCTransport"]

        def expires(*args, **kwargs):
            self.clock.return_value = self.manifest["expires_at"]
            return {"synthetic": "now-expired"}

        factory.return_value.side_effect = expires

        self.rejected(transport)

        factory.assert_called_once()
        factory.return_value.assert_called_once()

        print("PASS: Approval expiry during request rejects completed response without retry")

    def test_revision_change_during_request_discards_response(self):
        transport = self.transport()

        factory = self.factories["PinnedTLSLabRPCTransport"]

        def revoked(*args, **kwargs):
            self.revision_reader.return_value = 8
            return {"synthetic": "now-revoked"}

        factory.return_value.side_effect = revoked

        self.rejected(transport)

        factory.assert_called_once()
        factory.return_value.assert_called_once()

        print("PASS: Revision revocation during request prevents response acceptance")

    def test_emergency_disable_during_request_discards_response(self):
        transport = self.transport()

        factory = self.factories["PinnedTLSLabRPCTransport"]

        def disabled(*args, **kwargs):
            override = override_settings(
                BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED=False,
            )

            override.enable()
            self.addCleanup(override.disable)

            return {"synthetic": "disabled"}

        factory.return_value.side_effect = disabled

        self.rejected(transport)

        factory.return_value.assert_called_once()

        print("PASS: Emergency disable during request prevents successful response return")

    def test_invalid_signatures_and_requested_changes_block_construction(self):
        wrong_key = Ed25519PrivateKey.generate()

        invalid = self.transport(
            signature=wrong_key.sign(self.raw),
        )

        self.rejected(invalid)

        changed = copy.deepcopy(self.bindings)

        changed["publisher"]["port"] += 1

        invalid = self.transport(
            requested_bindings=changed,
        )

        self.rejected(invalid)
        self.no_factories()

        print("PASS: Invalid signed approval or changed endpoint blocks every transport")

    def test_unavailable_revision_source_is_sanitized_without_retry(self):
        self.revision_reader.side_effect = RuntimeError(
            "SYNTHETIC-PRIVATE-TRUST-SOURCE-DETAIL"
        )

        self.rejected(self.transport())

        self.revision_reader.assert_called_once()
        self.no_factories()

        print("PASS: Unavailable trusted revision source fails closed without secret disclosure")

    def test_existing_transport_failure_propagated_without_fallback(self):
        factory = self.factories["PinnedTLSLabRPCTransport"]

        original = RuntimeError(
            "synthetic-existing-transport-error"
        )

        factory.return_value.side_effect = original

        with self.assertRaises(RuntimeError) as caught:
            self.request(self.transport())

        self.assertIs(caught.exception, original)

        factory.assert_called_once()
        factory.return_value.assert_called_once()

        self.revision_reader.assert_called_once()

        self.factories[
            "PinnedTLSLabBTCPayTransport"
        ].assert_not_called()

        self.factories[
            "PinnedTLSLabSUITransport"
        ].assert_not_called()

        print("PASS: Existing transport errors propagate without retry or alternate route")

    def test_requested_configuration_is_defensive_snapshot(self):
        transport = self.transport()

        original = self.bindings["publisher"]["ipv4"]

        self.bindings["publisher"]["ipv4"] = "10.253.241.200"

        self.request(transport)

        factory = self.factories["PinnedTLSLabRPCTransport"]

        policy = factory.call_args.kwargs["endpoint_policy"]

        self.assertEqual(
            policy.resolve("publisher").ipv4,
            original,
        )

        print("PASS: Later configuration mutation cannot alter signed request destination")

    def test_each_request_constructs_new_policy_and_transport(self):
        transport = self.transport()

        factory = self.factories["PinnedTLSLabRPCTransport"]

        self.request(transport)
        self.request(transport)

        self.assertEqual(factory.call_count, 2)
        self.assertEqual(self.revision_reader.call_count, 4)

        first = factory.call_args_list[0].kwargs[
            "endpoint_policy"
        ]

        second = factory.call_args_list[1].kwargs[
            "endpoint_policy"
        ]

        self.assertIsNot(first, second)

        print("PASS: No successful signed approval policy or client is cached between requests")
