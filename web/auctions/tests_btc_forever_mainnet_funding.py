"""Synthetic wallet and signing responses; disposable DB only."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings

from . import (
    tests_btc_forever_mainnet_journal as journal_fixtures,
    tests_btc_forever_mainnet_publisher as publisher_fixtures,
    tests_btc_forever_publication_journal as regtest_fixtures,
)

from .tests_btc_forever_authorization import (
    SECOND,
    chain_proof,
)

from .btc_forever_contract import op_return_script
from .btc_forever_services import BTCForeverError

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_mainnet_funding import (
    fund_and_prepare_mainnet_publication,
)

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
)


FLAGS = {
    **journal_fixtures.FLAGS,
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED": True,
}


class SyntheticFundingRPC:

    def __init__(self, order, txid=None):
        self.fake = (
            publisher_fixtures.MainnetPublisherValidationTests(
                "test_valid_mainnet_proof"
            )
        )

        self.fake.setUp()

        self.fake.fixture.message = order.message
        self.fake.fixture.decoded["version"] = 2
        self.fake.fixture.decoded["locktime"] = 0

        self.fake.fixture.decoded["vout"][0]["scriptPubKey"]["hex"] = (
            op_return_script(order.message).hex()
        )

        if txid is not None:
            self.fake.fixture.txid = txid
            self.fake.fixture.decoded["txid"] = txid

        self.unspent = [{
            "txid": "b" * 64,
            "vout": 0,
            "amount": "0.01",
            "confirmations": 12,
            "safe": True,
            "solvable": True,
            "spendable": True,
        }]

        self.calls = []
        self.signs = 0
        self.complete = True
        self.bad_unsigned = False
        self.bad_signed = False

    def __call__(self, method, *args):
        self.calls.append(method)

        if method == "listunspent":
            return deepcopy(self.unspent)

        if method == "getrawchangeaddress":
            return "change"

        if method == "createrawtransaction":
            assert args[0] == [{
                "txid": "b" * 64,
                "vout": 0,
                "sequence": 0xfffffffe,
            }]

            assert args[1] == [
                {
                    "data": self.fake.fixture.message
                    .encode("utf-8").hex()
                },
                {"change": "0.00999800"},
            ]

            assert args[2:] == (0, False)

            return "cafe"

        if method == "decoderawtransaction":
            result = deepcopy(self.fake.fixture.decoded)

            if args == ("cafe",):
                if self.bad_unsigned:
                    result["vout"][0]["value"] = "0.000001"

            elif args == ("abcd",):
                if self.bad_signed:
                    result["vin"][0]["vout"] = 1

            else:
                raise AssertionError("Unexpected signed bytes")

            return result

        if method == "signrawtransactionwithwallet":
            assert args == ("cafe",)

            self.signs += 1

            return {
                "complete": self.complete,
                "hex": "abcd",
            }

        if method == "sendrawtransaction":
            raise AssertionError("Broadcast prohibited")

        return self.fake.rpc(method, *args)


@override_settings(**FLAGS)
class ControlledFundingTests(TransactionTestCase):

    def order(self, authorized=True, identities=None):
        return (
            regtest_fixtures.BTCForeverPublicationJournalTests
            .fixture(
                self,
                authorized=authorized,
                identities=identities,
            )
        )

    def fund(self, order, rpc, **overrides):
        options = {
            "order_id": order.pk,
            "rpc": rpc,
            "reverify_payment": chain_proof,
            "expected_wallet": "synthetic-publisher",
            "fee_sats": 200,
            "max_fee_sats": 1000,
            "max_fee_rate_sat_vb": 5,
            "min_input_confirmations": 2,
            "min_change_sats": 1000,
        }

        options.update(overrides)

        return fund_and_prepare_mainnet_publication(
            **options
        )

    def assert_unprepared(self, order):
        order.refresh_from_db()

        self.assertEqual(order.status, "paid")

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

    @override_settings(
        BTC_FOREVER_MAINNET_FUNDING_ENABLED=False
    )
    def test_disabled_before_any_rpc(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.calls, [])
        self.assert_unprepared(order)

    def test_unauthorized_or_mismatched_payment_never_signs(self):
        unauthorized = self.order(authorized=False)
        rpc = SyntheticFundingRPC(unauthorized)

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.fund(unauthorized, rpc)

        self.assertEqual(rpc.calls, [])

        paid = self.order()
        rpc = SyntheticFundingRPC(paid)

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.fund(
                paid,
                rpc,
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        self.assertEqual(rpc.calls, [])
        self.assert_unprepared(paid)

    def test_funding_signs_once_and_reserves_exact_input(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        journal_id = self.fund(order, rpc)

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        order.refresh_from_db()

        self.assertEqual(order.status, "prepared")
        self.assertEqual(row.status, "prepared")
        self.assertEqual(row.network, "main")
        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(row.fee_sats, 200)
        self.assertFalse(row.visible)

        self.assertEqual(
            list(row.inputs.values_list(
                "network", "previous_txid", "previous_vout"
            )),
            [("main", "b" * 64, 0)],
        )

        self.assertEqual(rpc.signs, 1)
        self.assertNotIn("sendrawtransaction", rpc.calls)

    def test_existing_journal_never_signs_again(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        journal_id = self.fund(order, rpc)

        calls = list(rpc.calls)

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.calls, calls)
        self.assertEqual(rpc.signs, 1)

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        self.assertEqual(row.signed_hex, "abcd")

    def test_reserved_funding_input_excluded_before_signing(self):
        first = self.order()
        second = self.order(identities=[SECOND])

        rpc1 = SyntheticFundingRPC(first)

        rpc2 = SyntheticFundingRPC(
            second, txid="1" * 64
        )

        self.fund(first, rpc1)

        with self.assertRaises(PublicationPreparationError):
            self.fund(
                second,
                rpc2,
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        self.assertEqual(rpc2.signs, 0)
        self.assert_unprepared(second)

    def test_invalid_policy_or_unsafe_input_never_signs(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc, fee_sats=1001)

        self.assertEqual(rpc.calls, [])

        rpc.unspent[0]["safe"] = False

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.signs, 0)
        self.assert_unprepared(order)

    def test_invalid_unsigned_transaction_never_signs(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        rpc.bad_unsigned = True

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.signs, 0)
        self.assert_unprepared(order)

    def test_changed_signed_input_never_persists(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        rpc.bad_signed = True

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.signs, 1)
        self.assert_unprepared(order)

    def test_incomplete_signing_never_persists(self):
        order = self.order()
        rpc = SyntheticFundingRPC(order)

        rpc.complete = False

        with self.assertRaises(PublicationPreparationError):
            self.fund(order, rpc)

        self.assertEqual(rpc.signs, 1)
        self.assert_unprepared(order)

    def test_concurrent_funding_signs_only_one_shared_input(self):
        self.assertEqual(connection.vendor, "postgresql")

        first = self.order()
        second = self.order(identities=[SECOND])

        rpc1 = SyntheticFundingRPC(first)

        rpc2 = SyntheticFundingRPC(
            second, txid="1" * 64
        )

        entries = [
            (first, rpc1, chain_proof),
            (
                second,
                rpc2,
                lambda current: chain_proof(
                    current, [SECOND]
                ),
            ),
        ]

        barrier = Barrier(2)

        def worker(entry):
            order, rpc, verifier = entry

            close_old_connections()

            try:
                barrier.wait(timeout=15)

                self.fund(
                    order,
                    rpc,
                    reverify_payment=verifier,
                )

                return "prepared"

            except PublicationPreparationError:
                return "rejected"

            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, entries))

        self.assertCountEqual(
            results,
            ["prepared", "rejected"],
        )

        self.assertEqual(rpc1.signs + rpc2.signs, 1)

        self.assertEqual(
            BTCForeverPublicationInput.objects.filter(
                network="main",
                previous_txid="b" * 64,
                previous_vout=0,
            ).count(),
            1,
        )

        first.refresh_from_db()
        second.refresh_from_db()

        self.assertCountEqual(
            [first.status, second.status],
            ["prepared", "paid"],
        )
