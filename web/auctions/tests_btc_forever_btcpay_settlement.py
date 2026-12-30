"""Disconnected BTC/DOGE settlement integration tests."""

from copy import deepcopy
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from . import tests_btc_forever_payment_verification as provider
from . import tests_btc_forever_chain_verification as chain

from .btc_forever_authorization import KEY, assert_authorized
from .btc_forever_chain_verification import ChainPaymentError, GENESIS
from .btc_forever_readonly_runtime import ReadOnlyRuntime
from .btc_forever_services import BTCForeverError
from .btc_forever_publication_prepare import PublicationPreparationError


AUTH = "auctions.btc_forever_authorization"


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED=True,
    BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_PUBLICATION_ENABLED=False,
    BTCPAY_STORE_ID="synthetic-store",
)
class BTCForeverBTCPaySettlementTests(TestCase):

    def fixture(self, method="btc"):
        order, invoice, methods = (
            provider.BTCForeverProviderTests.fixture(
                self, method
            )
        )

        rail = method.upper() + "-CHAIN"

        _, _, responses = (
            chain.BTCForeverChainTests.fixture(
                self, rail
            )
        )

        txid = "a" * 64
        block = "b" * 64
        destination = "synthetic-destination"

        selected = methods[0]

        selected["destination"] = destination
        selected["payments"][0]["id"] = txid + "-0"
        selected["payments"][0]["destination"] = destination

        responses[
            ("getrawtransaction", txid, 1)
        ]["vout"][0]["value"] = selected["payments"][0]["value"]

        responses[
            ("getblockheader", block)
        ]["confirmations"] = 100

        return order, invoice, methods, responses

    def runtime(self, order, invoice, methods, responses):
        def rpc(*, method, params, timeout_seconds):
            self.assertGreater(timeout_seconds, 0)

            return deepcopy(
                responses[(method, *params)]
            )

        def provider_read(*, method, path, timeout_seconds):
            self.assertEqual(method, "GET")
            self.assertGreater(timeout_seconds, 0)

            invoice_id = order.payment_intent.btcpay_invoice_id

            expected_invoice = (
                "/api/v1/stores/synthetic-store/invoices/"
                + invoice_id
            )

            expected_methods = (
                "/api/v1/invoices/"
                + invoice_id
                + "/payment-methods"
            )

            if path == expected_invoice:
                return deepcopy(invoice)

            if path == expected_methods:
                return deepcopy(methods)

            raise AssertionError("Unexpected provider path")

        btc = Mock(side_effect=rpc)
        doge = Mock(side_effect=rpc)
        btcpay = Mock(side_effect=provider_read)

        publisher = Mock(
            side_effect=AssertionError("Publisher prohibited")
        )

        sui = Mock(
            side_effect=AssertionError("SUI transport prohibited")
        )

        runtime = ReadOnlyRuntime(
            publisher_transport=publisher,
            btc_payment_transport=btc,
            doge_payment_transport=doge,
            btcpay_transport=btcpay,
            sui_checkpoint_transport=sui,
            store_id="synthetic-store",
            expected_wallet="synthetic-publisher",
        )

        return runtime, btc, doge, btcpay, publisher, sui

    def assert_unpaid(self, order):
        order.refresh_from_db()

        self.assertNotEqual(order.status, "paid")
        self.assertIsNone(order.paid_at)
        self.assertFalse(order.payment_claims.exists())

        order.payment_intent.refresh_from_db()

        self.assertNotIn(
            KEY, order.payment_intent.metadata
        )

    def authorize(self, runtime, order):
        with patch(
            AUTH + ".get_invoice",
            side_effect=AssertionError(
                "Legacy provider call prohibited"
            ),
        ) as legacy_invoice, patch(
            AUTH + ".get_invoice_payment_methods",
            side_effect=AssertionError(
                "Legacy provider call prohibited"
            ),
        ) as legacy_methods:

            result = runtime.authorize_reported_btcpay(
                order_id=order.pk
            )

            legacy_invoice.assert_not_called()
            legacy_methods.assert_not_called()

        return result

    def test_btc_independent_settlement(self):
        data = self.fixture()
        order = data[0]

        runtime, btc, doge, btcpay, publisher, sui = self.runtime(*data)

        record = self.authorize(runtime, order)

        order.refresh_from_db()

        self.assertEqual(order.status, "paid")
        self.assertEqual(order.payment_claims.count(), 1)

        self.assertEqual(
            order.payment_claims.get().rail,
            "BTC-CHAIN",
        )

        self.assertEqual(assert_authorized(order), record)
        self.assertTrue(btc.called)
        self.assertEqual(btcpay.call_count, 2)

        doge.assert_not_called()
        publisher.assert_not_called()
        sui.assert_not_called()

        btc.reset_mock()
        btcpay.reset_mock()

        self.assertEqual(
            self.authorize(runtime, order),
            record,
        )

        btc.assert_not_called()
        btcpay.assert_not_called()

        self.assertEqual(order.payment_claims.count(), 1)

    def test_doge_independent_settlement(self):
        data = self.fixture("doge")
        order = data[0]

        runtime, btc, doge, btcpay, publisher, sui = self.runtime(*data)

        self.authorize(runtime, order)

        order.refresh_from_db()

        self.assertEqual(order.status, "paid")

        self.assertEqual(
            order.payment_claims.get().rail,
            "DOGE-CHAIN",
        )

        self.assertTrue(doge.called)
        self.assertEqual(btcpay.call_count, 2)

        btc.assert_not_called()
        publisher.assert_not_called()
        sui.assert_not_called()

    def test_wrong_chain_rejected(self):
        data = self.fixture()
        order, _, _, responses = data

        responses[
            ("getblockhash", 0)
        ] = GENESIS["DOGE-CHAIN"]

        runtime = self.runtime(*data)[0]

        with self.assertRaises(
            (BTCForeverError, ChainPaymentError)
        ):
            self.authorize(runtime, order)

        self.assert_unpaid(order)

    def test_unconfirmed_payment_rejected(self):
        data = self.fixture()
        order, _, _, responses = data

        responses[
            ("getblockheader", "b" * 64)
        ]["confirmations"] = 0

        runtime = self.runtime(*data)[0]

        with self.assertRaises(
            (BTCForeverError, ChainPaymentError)
        ):
            self.authorize(runtime, order)

        self.assert_unpaid(order)

    def test_wrong_recipient_rejected(self):
        data = self.fixture()
        order, _, _, responses = data

        responses[
            ("getrawtransaction", "a" * 64, 1)
        ]["vout"][0]["scriptPubKey"]["address"] = "foreign-recipient"

        runtime = self.runtime(*data)[0]

        with self.assertRaises(
            (BTCForeverError, ChainPaymentError)
        ):
            self.authorize(runtime, order)

        self.assert_unpaid(order)

    def test_duplicate_output_claim_rejected(self):
        first = self.fixture()
        second = self.fixture()

        self.authorize(
            self.runtime(*first)[0], first[0]
        )

        with self.assertRaises(BTCForeverError):
            self.authorize(
                self.runtime(*second)[0], second[0]
            )

        self.assert_unpaid(second[0])

        first[0].refresh_from_db()

        self.assertEqual(first[0].status, "paid")
        self.assertEqual(first[0].payment_claims.count(), 1)

    def test_unreported_settlement_rejected(self):
        data = self.fixture()
        order = data[0]

        order.status = "awaiting_payment"
        order.save(update_fields=["status"])

        runtime, btc, doge, btcpay, _, _ = self.runtime(*data)

        with self.assertRaises(BTCForeverError):
            self.authorize(runtime, order)

        btc.assert_not_called()
        doge.assert_not_called()
        btcpay.assert_not_called()

        self.assert_unpaid(order)

    def test_disabled_gates_make_no_transport_calls(self):
        data = self.fixture()
        order = data[0]

        runtime, btc, doge, btcpay, publisher, sui = self.runtime(*data)

        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED",
            "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    expected_error = (
                        PublicationPreparationError
                        if flag in (
                            "BTC_FOREVER_ENABLED",
                            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
                        )
                        else BTCForeverError
                    )

                    with self.assertRaises(expected_error):
                        self.authorize(runtime, order)

        for transport in (
            btc, doge, btcpay, publisher, sui
        ):
            transport.assert_not_called()

        self.assert_unpaid(order)
