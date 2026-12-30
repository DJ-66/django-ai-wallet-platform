from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from core.btc_forever_config import (
    COMMERCIAL_FLAGS,
    FUNDING_SETTINGS,
    commercial_environment,
)

from auctions.btc_forever_commercial_config import (
    check_commercial_configuration,
    funding_policy,
)
from auctions.btc_forever_services import BTCForeverError


class CommercialEnvironmentTests(SimpleTestCase):

    def test_default_gates_are_closed(self):
        result = commercial_environment({})

        for name in COMMERCIAL_FLAGS:
            self.assertIs(result[name], False)

    def test_no_implicit_funding_defaults(self):
        result = commercial_environment({})

        for name in FUNDING_SETTINGS:
            self.assertEqual(result[name], 0)

    def test_only_explicit_true_enables_gate(self):
        name = "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED"

        for value in ("", "1", "yes", " true ", "false"):
            self.assertIs(
                commercial_environment({name: value})[name],
                False,
            )

        self.assertIs(
            commercial_environment({name: "true"})[name],
            True,
        )

    def test_lab_gates_are_not_mapped(self):
        names = (
            "BTC_FOREVER_DISCONNECTED_TRANSPORT_ENABLED",
            "BTC_FOREVER_DISCONNECTED_TLS_ENABLED",
            "BTC_FOREVER_PINNED_TLS_LAB_ENABLED",
            "BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED",
            "BTC_FOREVER_REGTEST_PUBLICATION_ENABLED",
        )

        result = commercial_environment(
            {name: "true" for name in names}
        )

        for name in names:
            self.assertNotIn(name, result)

    def test_invalid_numeric_values_fail_closed(self):
        name = "BTC_FOREVER_FEE_SATS"

        for value in ("", "-1", "1.5", "0", "abc"):
            self.assertEqual(
                commercial_environment({name: value})[name],
                0,
            )


@override_settings(
    BTCPAY_URL="https://payments.example.test",
    BTCPAY_STORE_ID="synthetic-store",
    BTCPAY_API_KEY="synthetic-test-token",
    FANZ_SUI_URL="https://sui.example.test",
    FANZ_SUI_API_TOKEN="synthetic-test-token",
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
    BTC_FOREVER_CHECKOUT_ENABLED=False,
)
class CommercialConfigurationTests(SimpleTestCase):

    def test_valid_configuration_without_transport(self):
        with patch(
            "socket.socket.connect",
            side_effect=AssertionError("Unexpected network access"),
        ):
            result = check_commercial_configuration()

        self.assertIs(result["configuration_valid"], True)
        self.assertIs(result["provider_requests"], False)
        self.assertIs(
            result["production_transports_qualified"], False
        )

    @override_settings(BTC_FOREVER_FEE_SATS=0)
    def test_missing_funding_policy_rejected(self):
        with self.assertRaises(BTCForeverError):
            funding_policy()

    @override_settings(BTC_FOREVER_FEE_SATS=1001)
    def test_fee_above_cap_rejected(self):
        with self.assertRaises(BTCForeverError):
            funding_policy()

    @override_settings(
        BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN=
            "http://payments.example.test"
    )
    def test_insecure_checkout_origin_rejected(self):
        with self.assertRaises(BTCForeverError):
            check_commercial_configuration()

    @override_settings(BTC_FOREVER_PUBLISHER_WALLET="")
    def test_missing_wallet_rejected(self):
        with self.assertRaises(BTCForeverError):
            check_commercial_configuration()

    def test_configuration_command_has_no_network_access(self):
        output = StringIO()

        with patch(
            "socket.socket.connect",
            side_effect=AssertionError("Unexpected network access"),
        ):
            call_command(
                "check_btc_forever_commercial",
                stdout=output,
            )

        text = output.getvalue()

        self.assertIn("Provider requests: NONE", text)
        self.assertIn("Checkout: DISABLED", text)
        self.assertNotIn("synthetic-test-token", text)
