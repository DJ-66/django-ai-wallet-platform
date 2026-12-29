"""Synthetic Bitcoin RPC and disposable PostgreSQL only."""

from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_mainnet_journal as fixtures

from .btc_forever_mainnet_observation import (
    OBSERVATION_METHODS,
    _ObservationRPC,
    reconcile_mainnet_publication,
)

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_services import BTCForeverError

from .models import BTCForeverPublication


FLAGS = {
    **fixtures.FLAGS,
    "BTC_FOREVER_MAINNET_OBSERVATION_ENABLED": True,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": False,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
}


class SyntheticObservationRPC:

    def __init__(self, fake):
        self.fake = fake
        self.txid = fake.fixture.txid
        self.calls = []

        self.wallet_tx = None
        self.mempool = None
        self.raw = "abcd"

        self.height = 899998
        self.block = "e" * 64
        self.active_block = self.block
        other_txid = next(
            char * 64
            for char in ("0", "1", "2")
            if char * 64 != self.txid
        )

        self.block_txs = [other_txid, self.txid]

        assert self.block_txs.count(self.txid) == 1

        self.confirmations = 3
        self.wallet_error = None

        fake.chain_checks = 0

    def confirmed(self, block=None):
        if block is not None:
            self.block = block
            self.active_block = block

        self.wallet_tx = {
            "txid": self.txid,
            "hex": "abcd",
            "confirmations": self.confirmations,
            "blockhash": self.block,
        }

        self.mempool = None

    def __call__(self, method, *args):
        self.calls.append(method)

        assert method in OBSERVATION_METHODS, method

        if method == "getblockhash":
            if args[0] == 0:
                return self.fake.genesis

            assert args[0] == self.height
            return self.active_block

        if method == "gettransaction":
            if self.wallet_error is not None:
                raise BitcoinRPCError(self.wallet_error)

            if self.wallet_tx is None:
                raise BitcoinRPCError(-5)

            return dict(self.wallet_tx)

        if method == "getmempoolentry":
            if self.mempool is None:
                raise BitcoinRPCError(-5)

            return dict(self.mempool)

        if method == "getrawtransaction":
            assert args[0] == self.txid
            return self.raw

        if method == "getblockheader":
            return {
                "hash": args[0],
                "height": self.height,
                "confirmations": self.confirmations,
            }

        if method == "getblock":
            return {
                "hash": args[0],
                "height": self.height,
                "nTx": len(self.block_txs),
                "tx": list(self.block_txs),
            }

        return self.fake.rpc(method, *args)


@override_settings(**FLAGS)
class MainnetPublicationObservationTests(TransactionTestCase):

    def setUp(self):
        helper = fixtures.MainnetPreparationJournalTests

        self.order = helper.order(self)
        self.fake = helper.synthetic_rpc(self, self.order)

        self.journal_id = helper.prepare(
            self, self.order, self.fake
        )

        self.rpc = SyntheticObservationRPC(self.fake)

        self.reserved = list(
            self.row().inputs.values_list(
                "pk", "network", "previous_txid", "previous_vout",
            )
        )

    def row(self):
        return BTCForeverPublication.objects.get(
            pk=self.journal_id
        )

    def reconcile(self, **overrides):
        options = {
            "order_id": self.order.pk,
            "rpc": self.rpc,
            "expected_wallet": "synthetic-publisher",
        }

        options.update(overrides)

        return reconcile_mainnet_publication(**options)

    def assert_state(self, expected):
        self.order.refresh_from_db()
        row = self.row()

        self.assertEqual(self.order.status, expected)
        self.assertEqual(row.status, expected)
        self.assertFalse(row.visible)
        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(row.txid, self.rpc.txid)

        self.assertEqual(
            list(row.inputs.values_list(
                "pk", "network", "previous_txid", "previous_vout",
            )),
            self.reserved,
        )

        if expected != "confirmed":
            self.assertEqual(row.confirmations, 0)
            self.assertIsNone(row.block_height)
            self.assertEqual(row.block_hash, "")
            self.assertIsNone(row.block_transaction_count)
            self.assertIsNone(row.block_tx_index)
            self.assertIsNone(row.verified_at)

        return row

    @override_settings(
        BTC_FOREVER_MAINNET_OBSERVATION_ENABLED=False
    )
    def test_disabled_before_any_rpc(self):
        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("prepared")

    def test_unauthorized_order_rejected_before_rpc(self):
        order = fixtures.MainnetPreparationJournalTests.order(
            self, authorized=False
        )

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.reconcile(order_id=order.pk)

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("prepared")

    def test_missing_durable_journal_rejected(self):
        order = fixtures.MainnetPreparationJournalTests.order(
            self,
            identities=[fixtures.SECOND],
        )

        with self.assertRaises(PublicationPreparationError):
            self.reconcile(order_id=order.pk)

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("prepared")

    def test_journal_binding_and_visibility_required(self):
        row = self.row()

        for field, invalid in (
            ("network", "regtest"),
            ("binding_sha256", "0" * 64),
            ("message_sha256", "0" * 64),
            ("status", "submitted"),
            ("visible", True),
        ):
            with self.subTest(field=field):
                original = getattr(row, field)

                BTCForeverPublication.objects.filter(
                    pk=row.pk
                ).update(**{field: invalid})

                with self.assertRaises(PublicationPreparationError):
                    self.reconcile()

                BTCForeverPublication.objects.filter(
                    pk=row.pk
                ).update(**{field: original})

        self.assertEqual(self.rpc.calls, [])
        self.assert_state("prepared")

    def test_missing_reservation_rejected(self):
        self.row().inputs.all().delete()

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assertNotIn("gettransaction", self.rpc.calls)
        self.assertEqual(self.row().status, "prepared")
        self.assertFalse(self.row().visible)

    def test_changed_transaction_or_payload_rejected(self):
        decoded = self.fake.fixture.decoded

        original_txid = decoded["txid"]
        decoded["txid"] = "0" * 64

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        decoded["txid"] = original_txid

        original_input = decoded["vin"][0]["txid"]
        decoded["vin"][0]["txid"] = "0" * 64

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        decoded["vin"][0]["txid"] = original_input

        decoded["vout"][0]["scriptPubKey"]["hex"] = "6a00"

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assertNotIn("gettransaction", self.rpc.calls)
        self.assert_state("prepared")

    def test_wrong_chain_genesis_or_wallet_rejected(self):
        self.fake.chain["chain"] = "regtest"

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.fake.chain["chain"] = "main"

        original = self.fake.genesis
        self.fake.genesis = "0" * 64

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.fake.genesis = original
        self.fake.wallet["walletname"] = "wrong-wallet"

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assertNotIn("gettransaction", self.rpc.calls)
        self.assert_state("prepared")

    def test_unknown_transaction_remains_prepared(self):
        self.assertEqual(self.reconcile(), "prepared")
        self.assert_state("prepared")

    def test_mempool_observation_and_subsequent_absence(self):
        self.rpc.mempool = {"vsize": 100}

        self.assertEqual(self.reconcile(), "submitted")
        self.assertEqual(self.reconcile(), "submitted")
        self.assert_state("submitted")

        self.rpc.mempool = None

        self.assertEqual(self.reconcile(), "submitted")
        self.assert_state("submitted")

    def test_independent_confirmation_remains_private(self):
        from .btc_forever_receipts import verify_receipt

        self.rpc.confirmed()

        receipt = verify_receipt(
            _ObservationRPC(self.rpc),
            network="main",
            txid=self.rpc.txid,
            block_hash=self.rpc.block,
            signed_hex="abcd",
            message=self.order.message,
        )

        self.assertEqual(receipt["block_tx_index"], 1)
        self.assertEqual(receipt["confirmations"], 3)

        self.rpc.calls.clear()

        self.assertEqual(self.reconcile(), "confirmed")

        row = self.assert_state("confirmed")

        self.assertEqual(row.confirmations, 3)
        self.assertEqual(row.block_height, self.rpc.height)
        self.assertEqual(row.block_hash, self.rpc.block)
        self.assertEqual(row.block_transaction_count, 2)
        self.assertEqual(row.block_tx_index, 1)
        self.assertIsNotNone(row.verified_at)

        self.assertIn("getblockheader", self.rpc.calls)
        self.assertIn("getblock", self.rpc.calls)
        self.assertIn("getrawtransaction", self.rpc.calls)

    def test_reorganization_requires_displacement_and_recovers(self):
        self.rpc.confirmed()
        self.assertEqual(self.reconcile(), "confirmed")

        self.rpc.wallet_tx = None

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assert_state("confirmed")

        replacement = "f" * 64
        self.rpc.active_block = replacement

        self.assertEqual(self.reconcile(), "reorg")
        self.assert_state("reorg")

        self.rpc.mempool = {"vsize": 100}

        self.assertEqual(self.reconcile(), "reorg")
        self.assert_state("reorg")

        self.rpc.confirmed(block=replacement)

        self.assertEqual(self.reconcile(), "confirmed")

        row = self.assert_state("confirmed")
        self.assertEqual(row.block_hash, replacement)

    def test_conflicted_transaction_retains_reservation(self):
        self.rpc.wallet_tx = {
            "txid": self.rpc.txid,
            "hex": "abcd",
            "confirmations": -1,
        }

        self.assertEqual(self.reconcile(), "reorg")
        self.assert_state("reorg")

    def test_wallet_and_mempool_bytes_must_match(self):
        self.rpc.confirmed()
        self.rpc.wallet_tx["hex"] = "cafe"

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.rpc.wallet_tx = None
        self.rpc.mempool = {"vsize": 100}
        self.rpc.raw = "cafe"

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assert_state("prepared")

    def test_invalid_block_membership_and_rpc_failure(self):
        self.rpc.confirmed()
        self.rpc.block_txs = ["0" * 64]

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.rpc.wallet_tx = None
        self.rpc.wallet_error = -28

        with self.assertRaises(BitcoinRPCError):
            self.reconcile()

        self.assert_state("prepared")

    def test_changed_chain_tip_rolls_back_observation(self):
        self.rpc.mempool = {"vsize": 100}
        self.fake.tip_after = "f" * 64

        with self.assertRaises(PublicationPreparationError):
            self.reconcile()

        self.assert_state("prepared")

    def test_read_only_boundary_rejects_all_mutating_methods(self):
        calls = []

        def forbidden(method, *args):
            calls.append(method)
            raise AssertionError("Unexpected RPC")

        readonly = _ObservationRPC(forbidden)

        for method in (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "fundrawtransaction",
            "walletcreatefundedpsbt",
            "walletprocesspsbt",
            "createrawtransaction",
            "getnewaddress",
            "getrawchangeaddress",
            "lockunspent",
            "sendtoaddress",
            "invalidateblock",
            "reconsiderblock",
        ):
            with self.subTest(method=method):
                with self.assertRaises(PublicationPreparationError):
                    readonly(method)

        self.assertEqual(calls, [])
        self.assert_state("prepared")
