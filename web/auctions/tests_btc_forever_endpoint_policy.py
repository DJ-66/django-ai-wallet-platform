"""Offline qualification of explicit read-only endpoint bindings."""

import os

from copy import deepcopy
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .btc_forever_endpoint_policy import (
    ROLES,
    ReadOnlyEndpointPolicy,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)


FLAGS = {
    "BTC_FOREVER_ENABLED": True,
    "BTC_FOREVER_READONLY_RUNTIME_ENABLED": True,
    "BTC_FOREVER_ENDPOINT_POLICY_ENABLED": True,
}


@override_settings(**FLAGS)
class ReadOnlyEndpointPolicyTests(SimpleTestCase):

    def bindings(self):
        # Documentation-only addresses and non-resolving names.
        # No actual connection to any listed destination is made.
        return {
            "publisher": {
                "hostname": "publisher.synthetic.invalid",
                "ipv4": "192.0.2.10",
                "port": 8443,
            },
            "btc": {
                "hostname": "btc.synthetic.invalid",
                "ipv4": "192.0.2.11",
                "port": 8443,
            },
            "doge": {
                "hostname": "doge.synthetic.invalid",
                "ipv4": "192.0.2.12",
                "port": 8443,
            },
            "btcpay": {
                "hostname": "btcpay.synthetic.invalid",
                "ipv4": "192.0.2.13",
                "port": 443,
            },
            "sui": {
                "hostname": "sui.synthetic.invalid",
                "ipv4": "192.0.2.14",
                "port": 443,
            },
        }

    def make_policy(self, approved=None, requested=None):
        if approved is None:
            approved = self.bindings()

        if requested is None:
            requested = deepcopy(approved)

        return ReadOnlyEndpointPolicy(
            approved_bindings=approved,
            requested_bindings=requested,
        )

    def assert_invalid_binding(self, field, value):
        values = self.bindings()

        values["publisher"][field] = value

        with self.assertRaises(
            PublicationPreparationError
        ):
            self.make_policy(
                approved=values,
                requested=deepcopy(values),
            )

    def test_disabled_policy_before_configuration_access(self):
        for flag in FLAGS:
            with self.subTest(flag=flag):
                with self.settings(**{flag: False}):
                    with self.assertRaisesRegex(
                        PublicationPreparationError,
                        "^Read-only endpoint policy disabled$",
                    ):
                        self.make_policy(
                            approved=object(),
                            requested=object(),
                        )

        print(
            "PASS: Independent endpoint policy gate fails closed"
        )

    def test_exact_five_explicit_role_bindings(self):
        policy = self.make_policy()

        values = self.bindings()

        for role in ROLES:
            binding = policy.resolve(role)

            self.assertEqual(
                binding.role, role
            )

            self.assertEqual(
                binding.hostname,
                values[role]["hostname"],
            )

            self.assertEqual(
                binding.ipv4,
                values[role]["ipv4"],
            )

            self.assertEqual(
                binding.port,
                values[role]["port"],
            )

        print(
            "PASS: Five exact explicit read-only endpoint bindings"
        )

    def test_missing_or_additional_roles_rejected(self):
        for operation in ("missing", "extra"):
            values = self.bindings()

            if operation == "missing":
                values.pop("doge")

            else:
                values["fallback"] = values["btc"]

            with self.subTest(operation=operation):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.make_policy(
                        requested=values
                    )

        print(
            "PASS: Missing and unexpected endpoint roles rejected"
        )

    def test_unknown_role_never_falls_back(self):
        policy = self.make_policy()

        for role in (
            "",
            "BTC",
            "unknown",
            "fallback",
            None,
        ):
            with self.subTest(role=role):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    policy.resolve(role)

        print(
            "PASS: Unknown endpoint role never falls back"
        )

    def test_malformed_configuration_rejected(self):
        for value in (
            [],
            (),
            "publisher",
            object(),
        ):
            with self.subTest(
                value_type=type(value)
            ):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.make_policy(
                        approved=value,
                        requested=value,
                    )

        print(
            "PASS: Malformed endpoint configuration rejected"
        )

    def test_hostname_injection_and_ambiguity_rejected(self):
        for hostname in (
            "https://publisher.synthetic.invalid",
            "user@publisher.synthetic.invalid",
            "publisher.synthetic.invalid/path",
            "publisher.synthetic.invalid?x=1",
            "publisher.synthetic.invalid#fragment",
            "publisher.synthetic.invalid:443",
            "publisher.synthetic.invalid.",
            " publisher.synthetic.invalid",
            "publisher.synthetic.invalid\n",
            "Publisher.synthetic.invalid",
            "publisher..invalid",
            "-publisher.synthetic.invalid",
            "publisher_.synthetic.invalid",
            "localhost",
            "2130706433",
            "127.000.000.001",
            "0x7f000001",
        ):
            with self.subTest(hostname=hostname):
                self.assert_invalid_binding(
                    "hostname", hostname
                )

        print(
            "PASS: URL injection and ambiguous TLS identities rejected"
        )

    def test_invalid_ipv4_pins_rejected(self):
        for address in (
            "::1",
            "::ffff:192.0.2.10",
            "192.0.2.010",
            "192.0.2.256",
            "192.0.2.10/24",
            "192.0.2.10:443",
            "192.0.2.10 ",
            "3221225994",
            3221225994,
        ):
            with self.subTest(address=address):
                self.assert_invalid_binding(
                    "ipv4", address
                )

        print(
            "PASS: Noncanonical and unsupported destination pins rejected"
        )

    def test_special_destination_ranges_rejected(self):
        for address in (
            "0.0.0.0",
            "0.0.0.1",
            "127.0.0.1",
            "127.1.2.3",
            "169.254.169.254",
            "169.254.1.2",
            "224.0.0.1",
            "240.0.0.1",
            "255.255.255.255",
        ):
            with self.subTest(address=address):
                self.assert_invalid_binding(
                    "ipv4", address
                )

        print(
            "PASS: Special-use and link-local destinations rejected"
        )

    def test_invalid_port_rejected(self):
        for port in (
            0,
            -1,
            65536,
            True,
            False,
            "443",
            443.0,
            None,
        ):
            with self.subTest(port=port):
                self.assert_invalid_binding(
                    "port", port
                )

        print(
            "PASS: Exact bounded integer TLS port required"
        )

    def test_literal_ip_identity_must_match_destination_pin(self):
        values = self.bindings()

        values["publisher"]["hostname"] = (
            values["publisher"]["ipv4"]
        )

        policy = self.make_policy(
            approved=values
        )

        binding = policy.resolve(
            "publisher"
        )

        self.assertEqual(
            binding.hostname,
            binding.ipv4,
        )

        self.assert_invalid_binding(
            "hostname", "192.0.2.99"
        )

        print(
            "PASS: Literal TLS IP identity requires matching destination pin"
        )

    def test_requested_endpoint_requires_exact_approval(self):
        approved = self.bindings()

        for field, value in (
            ("hostname", "replacement.synthetic.invalid"),
            ("ipv4", "192.0.2.99"),
            ("port", 9443),
        ):
            requested = deepcopy(approved)

            requested["publisher"][field] = value

            with self.subTest(field=field):
                with self.assertRaisesRegex(
                    PublicationPreparationError,
                    "^Requested endpoint binding not approved$",
                ):
                    self.make_policy(
                        approved=approved,
                        requested=requested,
                    )

        print(
            "PASS: Changed endpoint requires independent exact approval"
        )

    def test_chain_roles_cannot_share_pinned_destination(self):
        values = self.bindings()

        values["btc"]["ipv4"] = (
            values["publisher"]["ipv4"]
        )

        values["btc"]["port"] = (
            values["publisher"]["port"]
        )

        with self.assertRaises(
            PublicationPreparationError
        ):
            self.make_policy(
                approved=values
            )

        values = self.bindings()

        values["sui"] = deepcopy(
            values["btcpay"]
        )

        with self.assertRaises(
            PublicationPreparationError
        ):
            self.make_policy(
                approved=values
            )

        print(
            "PASS: Publisher and payment chain endpoint aliasing rejected"
        )

    def test_approved_bindings_are_immutable_snapshots(self):
        approved = self.bindings()

        requested = deepcopy(approved)

        policy = self.make_policy(
            approved=approved,
            requested=requested,
        )

        original = policy.resolve("publisher")

        approved["publisher"]["ipv4"] = "192.0.2.99"
        requested["publisher"]["hostname"] = "changed.invalid"

        self.assertEqual(
            policy.resolve("publisher"),
            original,
        )

        with self.assertRaises(
            FrozenInstanceError
        ):
            original.port = 9999

        with self.assertRaises(
            TypeError
        ):
            policy._bindings["publisher"] = original

        with self.assertRaises(
            FrozenInstanceError
        ):
            policy._bindings = {}

        print(
            "PASS: Endpoint bindings are immutable defensive snapshots"
        )

    def test_emergency_policy_gate_rechecked(self):
        policy = self.make_policy()

        for flag in FLAGS:
            with self.settings(**{flag: False}):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    policy.resolve("publisher")

        print(
            "PASS: Endpoint emergency disable rechecked on every lookup"
        )

    def test_no_network_dns_or_environment_discovery(self):
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError(
                "Unexpected DNS lookup"
            ),
        ) as dns, patch(
            "socket.create_connection",
            side_effect=AssertionError(
                "Unexpected connection"
            ),
        ) as connection, patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://synthetic.invalid:9999",
                "HTTPS_PROXY": "http://synthetic.invalid:9999",
                "BTC_FOREVER_ENDPOINT": "synthetic.invalid",
            },
        ):
            policy = self.make_policy()

            for role in ROLES:
                policy.resolve(role)

            dns.assert_not_called()
            connection.assert_not_called()

        print(
            "PASS: Endpoint validation performs no network or DNS discovery"
        )

        print(
            "PASS: Environment proxy and endpoint values ignored"
        )

    def test_credentials_and_unapproved_fields_rejected(self):
        for field in (
            "token",
            "password",
            "authorization",
            "username",
            "url",
            "proxy",
            "verify",
            "allow_insecure",
        ):
            values = self.bindings()

            values["publisher"][field] = (
                "SYNTHETIC-PRIVATE-VALUE"
            )

            with self.subTest(field=field):
                with self.assertRaises(
                    PublicationPreparationError
                ) as raised:
                    self.make_policy(
                        approved=values
                    )

                self.assertNotIn(
                    "SYNTHETIC-PRIVATE-VALUE",
                    str(raised.exception),
                )

        print(
            "PASS: Credentials and verification bypass fields excluded"
        )

        print(
            "PASS: Invalid configuration errors exclude supplied private values"
        )
