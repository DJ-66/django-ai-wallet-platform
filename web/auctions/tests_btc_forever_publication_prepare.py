import unittest

from .btc_forever_contract import op_return_script

from .btc_forever_publication_prepare import (
    REGTEST_GENESIS,
    PublicationPreparationError,
    validate_prepared_transaction,
)


class BTCForeverPreparationTests(unittest.TestCase):

    def setUp(self):
        self.message = "2027 Happy New Year! Fanz.to/BTC"
        self.chain = "regtest"
        self.genesis = REGTEST_GENESIS
        self.fee_limit = 1000
        self.allowed = True
        self.reported_fee = "0.000002"
        self.owned = True
        self.txid = "a" * 64

        self.decoded = {
            "txid": self.txid,
            "vin": [{
                "txid": "b" * 64,
                "vout": 0,
                "sequence": 0xfffffffe,
            }],
            "vout": [
                {
                    "n": 0,
                    "value": "0",
                    "scriptPubKey": {
                        "hex": op_return_script(
                            self.message
                        ).hex(),
                    },
                },
                {
                    "n": 1,
                    "value": "0.009998",
                    "scriptPubKey": {
                        "hex": "0014" + "00" * 20,
                        "address": "change",
                    },
                },
            ],
        }

    def rpc(self, method, *args):
        if method == "getblockchaininfo":
            return {"chain": self.chain}

        if method == "getblockhash":
            return self.genesis

        if method == "decoderawtransaction":
            return self.decoded

        if method == "getaddressinfo":
            return {
                "ismine": self.owned,
                "iswatchonly": False,
            }

        if method == "gettxout":
            return {
                "value": "0.01",
                "scriptPubKey": {"address": "input"},
            }

        if method == "testmempoolaccept":
            return [{
                "txid": self.txid,
                "allowed": self.allowed,
                "fees": {"base": self.reported_fee},
            }]

        raise AssertionError(
            "Unapproved RPC method: " + method
        )

    def validate(self):
        return validate_prepared_transaction(
            self.rpc,
            signed_hex="abcd",
            message=self.message,
            max_fee_sats=self.fee_limit,
        )

    def test_valid_transaction(self):
        result = self.validate()
        self.assertEqual(result["fee_sats"], 200)
        self.assertEqual(result["txid"], self.txid)
        self.assertEqual(result["signed_hex"], "abcd")
        self.assertEqual(
            result["inputs"],
            [{"txid": "b" * 64, "vout": 0}],
        )

    def test_mainnet_rejected(self):
        self.chain = "main"
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_wrong_genesis_rejected(self):
        self.genesis = "c" * 64
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_message_mismatch_rejected(self):
        self.message = "Different message"
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_nonzero_op_return_rejected(self):
        self.decoded["vout"][0]["value"] = "0.000001"
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_fee_limit_rejected(self):
        self.fee_limit = 199
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_foreign_wallet_rejected(self):
        self.owned = False
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_replaceable_transaction_rejected(self):
        self.decoded["vin"][0]["sequence"] = 0xfffffffd
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_mempool_rejection(self):
        self.allowed = False
        with self.assertRaises(PublicationPreparationError):
            self.validate()

    def test_independent_fee_mismatch(self):
        self.reported_fee = "0.000003"
        with self.assertRaises(PublicationPreparationError):
            self.validate()
