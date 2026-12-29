"""Synthetic RPC only. No Bitcoin nodes or real credentials."""

from django.test import SimpleTestCase, override_settings

from . import tests_btc_forever_publication_prepare as fixtures

from .btc_forever_mainnet_publisher import (
    MAINNET_GENESIS,
    READ_ONLY_METHODS,
    _ReadOnlyRPC,
    validate_mainnet_prepared_transaction,
)

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_MAINNET_PUBLISHER_VALIDATION_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
)
class MainnetPublisherValidationTests(SimpleTestCase):

    def setUp(self):
        self.fixture = fixtures.BTCForeverPreparationTests(
            "test_valid_transaction"
        )
        self.fixture.setUp()

        self.fixture.decoded["vsize"] = 100

        self.chain = {
            "chain": "main",
            "initialblockdownload": False,
            "blocks": 900000,
            "headers": 900000,
            "bestblockhash": "d" * 64,
        }

        self.genesis = MAINNET_GENESIS

        self.wallet = {
            "walletname": "synthetic-publisher",
            "private_keys_enabled": True,
            "descriptors": True,
            "scanning": False,
        }

        self.address_info = {
            "ismine": True,
            "iswatchonly": False,
            "solvable": True,
        }

        self.previous = {
            "bestblock": self.chain["bestblockhash"],
            "confirmations": 12,
            "coinbase": False,
            "value": "0.01",
            "scriptPubKey": {"address": "input"},
        }

        self.accepted_vsize = 100
        self.chain_checks = 0
        self.tip_after = None
        self.calls = []

    def rpc(self, method, *args):
        self.calls.append(method)

        self.assertIn(method, READ_ONLY_METHODS)

        if method == "getblockchaininfo":
            self.chain_checks += 1
            result = dict(self.chain)

            if self.tip_after and self.chain_checks > 1:
                result["bestblockhash"] = self.tip_after

            return result

        if method == "getblockhash":
            return self.genesis

        if method == "getwalletinfo":
            return dict(self.wallet)

        if method == "getaddressinfo":
            return dict(self.address_info)

        if method == "gettxout":
            return dict(self.previous)

        result = self.fixture.rpc(method, *args)

        if method == "testmempoolaccept":
            result[0]["vsize"] = self.accepted_vsize

        return result

    def validate(self, **overrides):
        options = {
            "signed_hex": "abcd",
            "message": self.fixture.message,
            "expected_wallet": "synthetic-publisher",
            "max_fee_sats": 1000,
            "max_fee_rate_sat_vb": 5,
            "min_input_confirmations": 2,
        }

        options.update(overrides)

        return validate_mainnet_prepared_transaction(
            self.rpc,
            **options,
        )

    @override_settings(
        BTC_FOREVER_MAINNET_PUBLISHER_VALIDATION_ENABLED=False
    )
    def test_disabled_before_rpc(self):
        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.assertEqual(self.calls, [])

    def test_valid_mainnet_proof(self):
        proof = self.validate()

        self.assertEqual(proof["network"], "main")
        self.assertEqual(proof["fee_sats"], 200)
        self.assertEqual(proof["vsize"], 100)
        self.assertEqual(proof["txid"], self.fixture.txid)
        self.assertEqual(proof["signed_hex"], "abcd")
        self.assertEqual(
            proof["validated_tip"],
            self.chain["bestblockhash"],
        )
        self.assertEqual(
            proof["inputs"],
            [{"txid": "b" * 64, "vout": 0}],
        )

        self.assertEqual(self.chain_checks, 2)

    def test_wrong_chain_or_genesis_rejected(self):
        self.chain["chain"] = "regtest"

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.chain["chain"] = "main"
        self.genesis = "c" * 64

        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_wrong_or_unavailable_wallet_rejected(self):
        for key, value in (
            ("walletname", "another-wallet"),
            ("private_keys_enabled", False),
            ("descriptors", False),
            ("scanning", {"duration": 10}),
        ):
            with self.subTest(key=key):
                original = self.wallet[key]
                self.wallet[key] = value

                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.validate()

                self.wallet[key] = original

    def test_unsynchronized_or_changed_tip_rejected(self):
        self.chain["initialblockdownload"] = True

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.chain["initialblockdownload"] = False
        self.chain_checks = 0
        self.tip_after = "e" * 64

        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_absolute_fee_and_fee_rate_limits(self):
        with self.assertRaises(PublicationPreparationError):
            self.validate(max_fee_sats=199)

        with self.assertRaises(PublicationPreparationError):
            self.validate(max_fee_rate_sat_vb=1)

    def test_input_confirmations_and_coinbase_maturity(self):
        self.previous["confirmations"] = 1

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.previous["coinbase"] = True
        self.previous["confirmations"] = 100

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.previous["confirmations"] = 101
        self.assertEqual(self.validate()["fee_sats"], 200)

        self.previous["bestblock"] = "e" * 64

        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_nonowned_watch_only_or_unsolvable_rejected(self):
        for key, value in (
            ("ismine", False),
            ("iswatchonly", True),
            ("solvable", False),
        ):
            with self.subTest(key=key):
                original = self.address_info[key]
                self.address_info[key] = value

                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.validate()

                self.address_info[key] = original

    def test_independent_mempool_size_and_fee_required(self):
        self.accepted_vsize = 101

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.accepted_vsize = 100
        self.fixture.reported_fee = "0.000003"

        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_malformed_response_fails_closed(self):
        self.fixture.decoded["vsize"] = False

        with self.assertRaises(PublicationPreparationError):
            self.validate()

        self.fixture.decoded["vsize"] = 100
        del self.fixture.decoded["vin"]

        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_invalid_policy_rejected_before_rpc(self):
        for options in (
            {"expected_wallet": ""},
            {"expected_wallet": " leading-space"},
            {"max_fee_sats": 0},
            {"max_fee_sats": True},
            {"max_fee_rate_sat_vb": -1},
            {"min_input_confirmations": False},
        ):
            with self.subTest(options=options):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.validate(**options)

        self.assertEqual(self.calls, [])

    def test_read_only_boundary_rejects_mutating_rpc(self):
        rpc = _ReadOnlyRPC(self.rpc)

        for method in (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "walletcreatefundedpsbt",
            "lockunspent",
            "createwallet",
            "invalidateblock",
        ):
            with self.subTest(method=method):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    rpc(method)

        self.assertEqual(self.calls, [])

    def test_invalid_content_and_duplicate_inputs_rejected(self):
        with self.assertRaises(PublicationPreparationError):
            self.validate(message="Different message")

        self.fixture.decoded["vin"].append(
            dict(self.fixture.decoded["vin"][0])
        )

        with self.assertRaises(PublicationPreparationError):
            self.validate()
