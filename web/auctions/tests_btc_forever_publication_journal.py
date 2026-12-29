"""Durable publication tests with synthetic RPC responses."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import (
    IntegrityError,
    close_old_connections,
    connection,
    transaction,
)

from django.test import (
    TransactionTestCase,
    override_settings,
)

from .tests_btc_forever_authorization import (
    FLAGS,
    SECOND,
    authorize_fixture,
    chain_proof,
    fixtures,
)

from .btc_forever_authorization import assert_authorized

from .btc_forever_contract import op_return_script

from .btc_forever_services import BTCForeverError

from .btc_forever_publication_prepare import (
    REGTEST_GENESIS,
    PublicationPreparationError,
)

from .btc_forever_publication_transport import (
    BitcoinRPCError,
)

from .btc_forever_publication_journal import (
    prepare_publication,
    process_publication,
)

from .btc_forever_wall import eligible_publications

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    BTCForeverPublicationInput,
)


JOURNAL_FLAGS = {
    **FLAGS,
    "BTC_FOREVER_PUBLICATION_ENABLED": True,
    "BTC_FOREVER_REGTEST_PUBLICATION_ENABLED": True,
    "BTC_FOREVER_WALL_ENABLED": True,
}

TXID = "c" * 64
BLOCK = "d" * 64
SIGNED = "abcd"


class SyntheticRPC:

    def __init__(self, message):
        self.message = message
        self.chain = "regtest"
        self.txid = TXID
        self.state = "unknown"
        self.sends = 0
        self.calls = []
        self.interrupt = False

    def __call__(self, method, *args):
        self.calls.append(method)

        if method == "getblockchaininfo":
            return {"chain": self.chain}

        if method == "getblockhash":
            return REGTEST_GENESIS if args[0] == 0 else BLOCK

        if method == "decoderawtransaction":
            return {
                "txid": self.txid,
                "vin": [{
                    "txid": "e" * 64,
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

        if method == "getaddressinfo":
            return {
                "ismine": True,
                "iswatchonly": False,
            }

        if method == "gettxout":
            return {
                "value": "0.01",
                "scriptPubKey": {
                    "address": "wallet-input",
                },
            }

        if method == "testmempoolaccept":
            return [{
                "txid": self.txid,
                "allowed": True,
                "fees": {"base": "0.000002"},
            }]

        if method == "gettransaction":
            if self.state == "unknown":
                raise BitcoinRPCError(-5)

            return {
                "hex": SIGNED,
                "confirmations": {
                    "submitted": 0,
                    "confirmed": 1,
                    "conflicted": -1,
                }[self.state],
                "blockhash": BLOCK,
            }

        if method == "getmempoolentry":
            if self.state != "submitted":
                raise BitcoinRPCError(-5)

            return {"vsize": 196}

        if method == "getrawtransaction":
            return SIGNED

        if method == "getblockheader":
            return {
                "height": 102,
                "confirmations": (
                    1 if self.state == "confirmed" else -1
                ),
            }

        if method == "getblock":
            return {
                "hash": BLOCK,
                "height": 102,
                "nTx": 2,
                "tx": ["f" * 64, TXID],
            }

        if method == "sendrawtransaction":
            if args != (SIGNED,):
                raise AssertionError("Signed bytes changed")

            self.sends += 1
            self.state = "submitted"

            if self.interrupt:
                self.interrupt = False

                raise ConnectionError(
                    "Accepted before connection interruption"
                )

            return TXID

        raise AssertionError("Unexpected RPC: " + method)


@override_settings(**JOURNAL_FLAGS)
class BTCForeverPublicationJournalTests(TransactionTestCase):

    def fixture(self, authorized=True, identities=None):
        order, _, _ = (
            fixtures.BTCForeverProviderTests.fixture(self)
        )

        if authorized:
            proof = chain_proof(order, identities)
            authorize_fixture(order, proof)
            order.refresh_from_db()

        return order

    def prepare(self, order, rpc, **overrides):
        options = {
            "order_id": order.pk,
            "rpc": rpc,
            "reverify_payment": chain_proof,
            "signed_hex": SIGNED,
            "max_fee_sats": 1000,
        }

        options.update(overrides)

        return prepare_publication(**options)

    def process(self, order, rpc, submit=False, **overrides):
        options = {
            "order_id": order.pk,
            "rpc": rpc,
            "reverify_payment": chain_proof,
            "max_fee_sats": 1000,
            "submit": submit,
        }

        options.update(overrides)

        return process_publication(**options)

    def assert_status(self, order, status):
        order.refresh_from_db()

        row = BTCForeverPublication.objects.get(order=order)

        self.assertEqual(order.status, status)
        self.assertEqual(row.status, status)
        self.assertEqual(row.txid, TXID)
        self.assertEqual(row.signed_hex, SIGNED)
        self.assertFalse(row.visible)

        assert_authorized(order)

        return row

    @override_settings(
        BTC_FOREVER_REGTEST_PUBLICATION_ENABLED=False
    )
    def test_disabled_journal_never_calls_rpc(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, rpc)

        self.assertEqual(rpc.calls, [])
        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

    def test_unauthorized_order_rejected(self):
        order = self.fixture(authorized=False)
        rpc = SyntheticRPC(order.message)

        with self.assertRaises(BTCForeverError):
            self.prepare(order, rpc)

        self.assertEqual(rpc.calls, [])

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

    def test_fresh_payment_identity_mismatch_rejected(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(
                order,
                rpc,
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        self.assertEqual(rpc.calls, [])

    def test_mainnet_preparation_rejected(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)
        rpc.chain = "main"

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, rpc)

        self.assertEqual(rpc.sends, 0)

    def test_prepare_is_durable_and_idempotent(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        first = self.prepare(order, rpc)
        second = self.prepare(order, rpc)

        self.assertEqual(first, second)

        row = self.assert_status(order, "prepared")

        self.assertEqual(row.fee_sats, 200)
        self.assertEqual(row.network, "regtest")
        self.assertEqual(row.op_return_vout, 0)

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order=order
            ).count(),
            1,
        )

        self.assertEqual(rpc.sends, 0)

    def test_prepared_signed_bytes_cannot_be_replaced(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        self.prepare(order, rpc)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, rpc, signed_hex="abce")

        self.assert_status(order, "prepared")
        self.assertEqual(rpc.sends, 0)

    def test_prepare_requires_outermost_transaction(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                self.prepare(order, rpc)

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

        self.assertEqual(rpc.calls, [])

    def test_submit_requires_preexisting_durable_journal(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        with self.assertRaises(
            BTCForeverPublication.DoesNotExist
        ):
            self.process(order, rpc, submit=True)

        self.assertEqual(rpc.calls, [])

    def test_interrupted_submission_recovers_after_rollback(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        self.prepare(order, rpc)

        rpc.interrupt = True

        with self.assertRaises(ConnectionError):
            self.process(order, rpc, submit=True)

        self.assertEqual(rpc.sends, 1)

        self.assert_status(order, "prepared")

        result = self.process(order, rpc, submit=True)

        self.assertEqual(result, "submitted")
        self.assert_status(order, "submitted")
        self.assertEqual(rpc.sends, 1)

    def test_confirmation_reorg_and_regtest_wall_exclusion(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        self.prepare(order, rpc)
        self.process(order, rpc, submit=True)

        rpc.state = "confirmed"

        self.process(order, rpc)

        row = self.assert_status(order, "confirmed")

        self.assertEqual(row.block_height, 102)
        self.assertEqual(row.block_hash, BLOCK)
        self.assertEqual(row.block_transaction_count, 2)
        self.assertEqual(row.block_tx_index, 1)
        self.assertEqual(row.confirmations, 1)
        self.assertIsNotNone(row.verified_at)

        self.assertNotIn(
            row.pk,
            [item.pk for item in eligible_publications()],
        )

        rpc.state = "submitted"

        self.process(order, rpc)

        row = self.assert_status(order, "reorg")

        self.assertIsNone(row.block_height)
        self.assertEqual(row.block_hash, "")
        self.assertEqual(row.confirmations, 0)
        self.assertIsNone(row.verified_at)

        rpc.state = "confirmed"

        self.process(order, rpc)

        self.assert_status(order, "confirmed")
        self.assertEqual(rpc.sends, 1)

    def test_conflicted_transaction_not_resubmitted(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        self.prepare(order, rpc)

        rpc.state = "conflicted"

        self.process(order, rpc, submit=True)

        self.assert_status(order, "reorg")
        self.assertEqual(rpc.sends, 0)

    def test_duplicate_txid_across_orders_rejected(self):
        first = self.fixture()
        second = self.fixture(identities=[SECOND])

        self.prepare(first, SyntheticRPC(first.message))

        with self.assertRaises(IntegrityError):
            self.prepare(
                second,
                SyntheticRPC(second.message),
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        second.refresh_from_db()

        self.assertEqual(second.status, "paid")

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=second
            ).exists()
        )

    def concurrent(self, callback):
        self.assertEqual(connection.vendor, "postgresql")

        barrier = Barrier(2)

        def worker(_):
            close_old_connections()

            try:
                barrier.wait(timeout=15)
                return callback()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker, range(2)))

    def test_concurrent_prepare_creates_one_journal(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        result = self.concurrent(
            lambda: self.prepare(order, rpc)
        )

        self.assertEqual(result[0], result[1])

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order=order
            ).count(),
            1,
        )

        self.assert_status(order, "prepared")

    def test_concurrent_submit_broadcasts_exactly_once(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        self.prepare(order, rpc)

        result = self.concurrent(
            lambda: self.process(order, rpc, submit=True)
        )

        self.assertEqual(
            result,
            ["submitted", "submitted"],
        )

        self.assertEqual(rpc.sends, 1)
        self.assert_status(order, "submitted")


    def test_distinct_transactions_cannot_reserve_same_input(self):
        first = self.fixture()
        second = self.fixture(identities=[SECOND])

        rpc1 = SyntheticRPC(first.message)
        rpc2 = SyntheticRPC(second.message)

        rpc2.txid = "1" * 64

        first_id = self.prepare(first, rpc1)

        with self.assertRaises(IntegrityError):
            self.prepare(
                second,
                rpc2,
                signed_hex="abce",
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        second.refresh_from_db()

        self.assertEqual(second.status, "paid")

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=second
            ).exists()
        )

        self.assertEqual(
            BTCForeverPublicationInput.objects.get(
                network="regtest",
                previous_txid="e" * 64,
                previous_vout=0,
            ).publication_id,
            first_id,
        )

        self.assertEqual(rpc1.sends + rpc2.sends, 0)

    def test_missing_input_reservation_prevents_submission(self):
        order = self.fixture()
        rpc = SyntheticRPC(order.message)

        journal_id = self.prepare(order, rpc)

        row = BTCForeverPublication.objects.get(pk=journal_id)

        self.assertEqual(row.inputs.count(), 1)

        row.inputs.all().delete()

        with self.assertRaises(PublicationPreparationError):
            self.process(order, rpc, submit=True)

        self.assertEqual(rpc.sends, 0)
        self.assert_status(order, "prepared")

    def test_concurrent_orders_cannot_share_funding_input(self):
        self.assertEqual(connection.vendor, "postgresql")

        first = self.fixture()
        second = self.fixture(identities=[SECOND])

        rpc1 = SyntheticRPC(first.message)
        rpc2 = SyntheticRPC(second.message)

        rpc2.txid = "1" * 64

        barrier = Barrier(2)

        entries = [
            (first, rpc1, SIGNED, chain_proof),
            (
                second,
                rpc2,
                "abce",
                lambda current: chain_proof(current, [SECOND]),
            ),
        ]

        def worker(entry):
            order, rpc, signed, verifier = entry

            close_old_connections()

            try:
                barrier.wait(timeout=15)

                self.prepare(
                    order,
                    rpc,
                    signed_hex=signed,
                    reverify_payment=verifier,
                )

                return "prepared"

            except IntegrityError:
                return "rejected"

            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, entries))

        self.assertCountEqual(
            results,
            ["prepared", "rejected"],
        )

        self.assertEqual(
            BTCForeverPublicationInput.objects.filter(
                network="regtest",
                previous_txid="e" * 64,
                previous_vout=0,
            ).count(),
            1,
        )

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order_id__in=[first.pk, second.pk]
            ).count(),
            1,
        )

        self.assertEqual(rpc1.sends + rpc2.sends, 0)
