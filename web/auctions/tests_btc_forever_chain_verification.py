"""Standard-library tests with disconnected synthetic RPC."""

import unittest
from copy import deepcopy

from .btc_forever_chain_verification import (
    GENESIS,
    ChainPaymentError,
    verify_chain_outputs,
)


class BTCForeverChainTests(unittest.TestCase):

    def fixture(self, rail="BTC-CHAIN"):
        txid = "a" * 64
        block = "b" * 64
        identity = txid + "-0"

        report = {
            "provider_verified": True,
            "publication_authorized": False,
            "chain_verified": False,
            "rail": rail,
            "received": "0.001",
            "payment_ids": [identity],
        }

        methods = [{
            "paymentMethodId": rail,
            "destination": "synthetic-destination",
            "payments": [{
                "id": identity,
                "status": "Settled",
                "destination":
                    "synthetic-destination",
                "value": "0.001",
            }],
        }]

        responses = {
            ("getblockchaininfo",): {
                "chain": "main",
            },
            ("getblockhash", 0): GENESIS[rail],
            ("getblockhash", 102): block,

            ("getrawtransaction", txid, 1): {
                "txid": txid,
                "blockhash": block,
                "vout": [{
                    "n": 0,
                    "value": "0.001",
                    "scriptPubKey": {
                        "address": "synthetic-destination",
                    },
                }],
            },

            ("getblockheader", block): {
                "hash": block,
                "height": 102,
                "confirmations": 2,
            },

            ("getblock", block, 1): {
                "hash": block,
                "height": 102,
                "tx": ["c" * 64, txid],
            },
        }

        return report, methods, responses

    def verify(self, report, methods, responses, **kwargs):
        return verify_chain_outputs(
            lambda *args: deepcopy(responses[args]),
            provider_report=report,
            payment_methods=methods,
            **kwargs,
        )

    def test_btc_confirmed_output(self):
        result = self.verify(*self.fixture())

        self.assertTrue(result["chain_verified"])
        self.assertFalse(result["publication_authorized"])

        self.assertEqual(
            result["confirmed_atomic_units"],
            "100000",
        )

    def test_doge_legacy_output_address(self):
        report, methods, rpc = self.fixture("DOGE-CHAIN")

        tx = rpc[("getrawtransaction", "a" * 64, 1)]

        tx["vout"][0]["scriptPubKey"] = {
            "addresses": ["synthetic-destination"]
        }

        result = self.verify(report, methods, rpc)

        self.assertEqual(result["rail"], "DOGE-CHAIN")
        self.assertTrue(result["chain_verified"])

    def test_wrong_genesis_rejected(self):
        report, methods, rpc = self.fixture()

        rpc[("getblockhash", 0)] = GENESIS["DOGE-CHAIN"]

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_insufficient_confirmations_rejected(self):
        report, methods, rpc = self.fixture()

        with self.assertRaises(ChainPaymentError):
            self.verify(
                report, methods, rpc,
                minimum_confirmations=3,
            )

        rpc[("getblockheader", "b" * 64)][
            "confirmations"
        ] = 0

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_wrong_destination_rejected(self):
        report, methods, rpc = self.fixture()

        rpc[("getrawtransaction", "a" * 64, 1)][
            "vout"
        ][0]["scriptPubKey"]["address"] = "wrong-address"

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_wrong_amount_rejected(self):
        report, methods, rpc = self.fixture()

        rpc[("getrawtransaction", "a" * 64, 1)][
            "vout"
        ][0]["value"] = "0.0009"

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_missing_block_membership_rejected(self):
        report, methods, rpc = self.fixture()

        rpc[("getblock", "b" * 64, 1)]["tx"] = ["c" * 64]

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_displaced_block_rejected(self):
        report, methods, rpc = self.fixture()

        rpc[("getblockhash", 102)] = "d" * 64

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_duplicate_payment_output_rejected(self):
        report, methods, rpc = self.fixture()

        methods[0]["payments"].append(
            deepcopy(methods[0]["payments"][0])
        )

        with self.assertRaises(ChainPaymentError):
            self.verify(report, methods, rpc)

    def test_reorganization_during_verification(self):
        report, methods, responses = self.fixture()

        calls = 0

        def rpc(*args):
            nonlocal calls

            if args == ("getblockhash", 102):
                calls += 1

                if calls > 1:
                    return "d" * 64

            return deepcopy(responses[args])

        with self.assertRaises(ChainPaymentError):
            verify_chain_outputs(
                rpc,
                provider_report=report,
                payment_methods=methods,
            )
