"""Synthetic mainnet RPC responses; disposable PostgreSQL only."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import (
    IntegrityError,
    close_old_connections,
    connection,
    transaction,
)
from django.test import TransactionTestCase, override_settings

from . import (
    tests_btc_forever_publication_journal as regtest_fixtures,
    tests_btc_forever_mainnet_publisher as mainnet_fixtures,
)

from .tests_btc_forever_authorization import (
    SECOND,
    chain_proof,
)

from .btc_forever_authorization import assert_authorized
from .btc_forever_contract import message_digest, op_return_script
from .btc_forever_services import BTCForeverError

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)

from .btc_forever_mainnet_journal import (
    prepare_mainnet_publication,
)

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
)


FLAGS = {
    **regtest_fixtures.JOURNAL_FLAGS,
    "BTC_FOREVER_REGTEST_PUBLICATION_ENABLED": False,
    "BTC_FOREVER_MAINNET_PUBLISHER_VALIDATION_ENABLED": True,
    "BTC_FOREVER_MAINNET_JOURNAL_ENABLED": True,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
}


@override_settings(**FLAGS)
class MainnetPreparationJournalTests(TransactionTestCase):

    def order(self, authorized=True, identities=None):
        return (
            regtest_fixtures.BTCForeverPublicationJournalTests
            .fixture(
                self,
                authorized=authorized,
                identities=identities,
            )
        )

    def synthetic_rpc(self, order, txid=None):
        fake = mainnet_fixtures.MainnetPublisherValidationTests(
            "test_valid_mainnet_proof"
        )

        fake.setUp()
        fake.fixture.message = order.message

        fake.fixture.decoded["vout"][0]["scriptPubKey"]["hex"] = (
            op_return_script(order.message).hex()
        )

        if txid is not None:
            fake.fixture.txid = txid
            fake.fixture.decoded["txid"] = txid

        return fake

    def prepare(self, order, fake, **overrides):
        options = {
            "order_id": order.pk,
            "rpc": fake.rpc,
            "reverify_payment": chain_proof,
            "signed_hex": "abcd",
            "expected_wallet": "synthetic-publisher",
            "max_fee_sats": 1000,
            "max_fee_rate_sat_vb": 5,
            "min_input_confirmations": 2,
        }

        options.update(overrides)

        return prepare_mainnet_publication(**options)

    def assert_unprepared(self, order):
        order.refresh_from_db()

        self.assertEqual(order.status, "paid")

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

        self.assertFalse(
            BTCForeverPublicationInput.objects.filter(
                publication__order=order
            ).exists()
        )

    @override_settings(
        BTC_FOREVER_MAINNET_JOURNAL_ENABLED=False
    )
    def test_disabled_before_rpc_or_journal_creation(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, fake)

        self.assertEqual(fake.calls, [])
        self.assert_unprepared(order)

    def test_unauthorized_order_rejected_before_rpc(self):
        order = self.order(authorized=False)
        fake = self.synthetic_rpc(order)

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.prepare(order, fake)

        self.assertEqual(fake.calls, [])

        self.assertFalse(
            BTCForeverPublication.objects.filter(
                order=order
            ).exists()
        )

    def test_exact_durable_reservation_and_idempotent_prepare(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        journal_id = self.prepare(order, fake)

        order.refresh_from_db()

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        self.assertEqual(order.status, "prepared")
        self.assertEqual(row.status, "prepared")
        self.assertEqual(row.network, "main")

        self.assertEqual(
            row.binding_sha256,
            order.binding_sha256,
        )

        self.assertEqual(
            row.message_sha256,
            message_digest(order.message),
        )

        self.assertEqual(
            row.txid,
            fake.fixture.txid,
        )

        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(row.fee_sats, 200)
        self.assertFalse(row.visible)

        self.assertEqual(
            list(row.inputs.values_list(
                "network",
                "previous_txid",
                "previous_vout",
            )),
            [("main", "b" * 64, 0)],
        )

        assert_authorized(order)

        self.assertEqual(
            self.prepare(order, fake),
            journal_id,
        )

        self.assertEqual(row.inputs.count(), 1)

        self.assertEqual(
            BTCForeverPublication.objects.filter(
                order=order
            ).count(),
            1,
        )

    def test_replacement_signed_bytes_rejected(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        journal_id = self.prepare(order, fake)
        calls = list(fake.calls)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(
                order,
                fake,
                signed_hex="abce",
            )

        self.assertEqual(fake.calls, calls)

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        self.assertEqual(row.signed_hex, "abcd")
        self.assertEqual(row.inputs.count(), 1)

    def test_missing_or_mismatched_reservation_fails_closed(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        journal_id = self.prepare(order, fake)

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        # Deliberate corruption in the disposable test DB.
        row.inputs.update(previous_vout=1)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, fake)

        self.assertEqual(
            row.inputs.get().previous_vout,
            1,
        )

        row.inputs.all().delete()

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, fake)

        self.assertEqual(row.inputs.count(), 0)

        row.refresh_from_db()
        self.assertEqual(row.status, "prepared")

    def test_duplicate_input_across_orders_rejected_atomically(self):
        first = self.order()
        second = self.order(identities=[SECOND])

        rpc1 = self.synthetic_rpc(first)

        rpc2 = self.synthetic_rpc(
            second,
            txid="1" * 64,
        )

        first_id = self.prepare(first, rpc1)

        with self.assertRaises(IntegrityError):
            self.prepare(
                second,
                rpc2,
                signed_hex="abce",
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        self.assert_unprepared(second)

        self.assertEqual(
            BTCForeverPublicationInput.objects.get(
                network="main",
                previous_txid="b" * 64,
                previous_vout=0,
            ).publication_id,
            first_id,
        )

    def test_concurrent_orders_cannot_share_mainnet_input(self):
        self.assertEqual(connection.vendor, "postgresql")

        first = self.order()
        second = self.order(identities=[SECOND])

        entries = [
            (
                first,
                self.synthetic_rpc(first),
                "abcd",
                chain_proof,
            ),
            (
                second,
                self.synthetic_rpc(
                    second,
                    txid="1" * 64,
                ),
                "abce",
                lambda current: chain_proof(
                    current, [SECOND]
                ),
            ),
        ]

        barrier = Barrier(2)

        def worker(entry):
            order, fake, signed, verifier = entry

            close_old_connections()

            try:
                barrier.wait(timeout=15)

                self.prepare(
                    order,
                    fake,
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
                network="main",
                previous_txid="b" * 64,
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

        first.refresh_from_db()
        second.refresh_from_db()

        self.assertCountEqual(
            [first.status, second.status],
            ["prepared", "paid"],
        )

    def test_payment_reverification_mismatch_prevents_journal(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        with self.assertRaises(
            (BTCForeverError, PublicationPreparationError)
        ):
            self.prepare(
                order,
                fake,
                reverify_payment=lambda current:
                    chain_proof(current, [SECOND]),
            )

        self.assertEqual(fake.calls, [])
        self.assert_unprepared(order)

    def test_existing_regtest_journal_never_adopted(self):
        order = self.order()

        regtest_rpc = regtest_fixtures.SyntheticRPC(
            order.message
        )

        with override_settings(
            BTC_FOREVER_REGTEST_PUBLICATION_ENABLED=True
        ):
            journal_id = (
                regtest_fixtures.prepare_publication(
                    order_id=order.pk,
                    rpc=regtest_rpc,
                    reverify_payment=chain_proof,
                    signed_hex=regtest_fixtures.SIGNED,
                    max_fee_sats=1000,
                )
            )

        fake = self.synthetic_rpc(order)

        with self.assertRaises(PublicationPreparationError):
            self.prepare(order, fake)

        self.assertEqual(fake.calls, [])

        row = BTCForeverPublication.objects.get(
            pk=journal_id
        )

        self.assertEqual(row.network, "regtest")
        self.assertEqual(row.status, "prepared")
        self.assertFalse(row.visible)

    def test_requires_outermost_durable_transaction(self):
        order = self.order()
        fake = self.synthetic_rpc(order)

        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                self.prepare(order, fake)

        self.assertEqual(fake.calls, [])
        self.assert_unprepared(order)
