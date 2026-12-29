"""Read-only runtime qualification with synthetic transports only."""

from copy import deepcopy
from datetime import timedelta

from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import tests_btc_forever_mainnet_lifecycle as lifecycle
from . import tests_btc_forever_payment_reverification as payment_fixtures
from . import tests_btc_forever_payment_publication_lifecycle as integrated

from .btc_forever_chain_verification import ChainPaymentError
from .btc_forever_publication_prepare import PublicationPreparationError
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_readonly_runtime import (
    ReadOnlyRuntime,
    ReadOnlyRuntimeError,
)
from .btc_forever_services import BTCForeverError
from .btc_forever_wall import public_receipt

from .models import BTCForeverPublication


FLAGS = {
    **integrated.FLAGS,
    "BTC_FOREVER_READONLY_RUNTIME_ENABLED": True,
    "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED": True,
}


REJECTED = (
    BTCForeverError,
    ChainPaymentError,
    PublicationPreparationError,
)


@override_settings(**FLAGS)
class ReadOnlyRuntimeTests(TransactionTestCase):

    initialize = integrated.PaymentPublicationLifecycleTests.initialize
    snapshot = payment_fixtures.PaymentReverificationTests.snapshot
    btcpay_fixture = payment_fixtures.PaymentReverificationTests.btcpay_fixture
    sui_fixture = payment_fixtures.PaymentReverificationTests.sui_fixture

    prepare = lifecycle.MainnetIntegratedLifecycleTests.prepare
    row = lifecycle.MainnetIntegratedLifecycleTests.row
    submit = lifecycle.MainnetIntegratedLifecycleTests.submit
    release = lifecycle.MainnetIntegratedLifecycleTests.release
    attempt = lifecycle.MainnetIntegratedLifecycleTests.attempt
    attempt_binding = lifecycle.MainnetIntegratedLifecycleTests.attempt_binding

    assert_state = integrated.PaymentPublicationLifecycleTests.assert_state
    assert_payment_preserved = (
        integrated.PaymentPublicationLifecycleTests.assert_payment_preserved
    )

    def setUp(self):
        self.calls = []
        self.fixture = None
        self.rpc = None

    def make_runtime(self, **overrides):
        options = {
            "publisher_transport": self.publisher_transport,
            "btc_payment_transport": self.btc_transport,
            "doge_payment_transport": self.doge_transport,
            "btcpay_transport": self.provider_transport,
            "sui_checkpoint_transport": self.sui_transport,
            "store_id": "synthetic-store",
            "expected_wallet": "synthetic-publisher",
        }

        options.update(overrides)

        return ReadOnlyRuntime(**options)

    def publisher_transport(
        self, *, method, params, timeout_seconds
    ):
        self.calls.append(
            ("publisher", method, params, timeout_seconds)
        )

        self.assertIsNotNone(self.rpc)

        return self.rpc(method, *params)

    def btc_transport(
        self, *, method, params, timeout_seconds
    ):
        self.calls.append(
            ("btc", method, params, timeout_seconds)
        )

        return deepcopy(
            self.fixture[3][(method, *params)]
        )

    def doge_transport(
        self, *, method, params, timeout_seconds
    ):
        self.calls.append(
            ("doge", method, params, timeout_seconds)
        )

        return deepcopy(
            self.fixture[3][(method, *params)]
        )

    def provider_transport(
        self, *, method, path, timeout_seconds
    ):
        self.calls.append(
            ("btcpay", method, path, timeout_seconds)
        )

        self.assertEqual(method, "GET")

        invoice = self.fixture[1]

        expected = (
            "/api/v1/stores/synthetic-store/invoices/"
            + invoice["id"]
        )

        if path == expected:
            return deepcopy(invoice)

        self.assertEqual(
            path,
            "/api/v1/invoices/"
            + invoice["id"]
            + "/payment-methods",
        )

        return deepcopy(self.fixture[2])

    def sui_transport(self, *, timeout_seconds, **kwargs):
        self.calls.append(
            ("sui", deepcopy(kwargs), timeout_seconds)
        )

        return deepcopy(self.fixture[1])

    def payment(self, current):
        self.payment_calls.append(current.pk)

        self.assertEqual(current.pk, self.order.pk)

        return self.runtime.reverify_payment(current)

    def setup_payment(self, rail):
        self.initialize(rail)
        self.runtime = self.make_runtime()

    def ready_visible_receipt(self):
        self.setup_payment("btc")

        # Existing separately qualified synthetic funding and
        # submission services remain independently controlled.
        self.prepare()

        self.assertEqual(
            self.submit(),
            "submitted",
        )

        self.rpc.confirmed()

        self.assertTrue(self.release())

        self.assert_state("confirmed", True)

        BTCForeverPublication.objects.filter(
            pk=self.journal_id
        ).update(
            verified_at=(
                timezone.now() - timedelta(hours=2)
            ),
        )

        self.calls.clear()

        return self.attempt_binding()

    @override_settings(
        BTC_FOREVER_READONLY_RUNTIME_ENABLED=False
    )
    def test_disabled_runtime_before_any_transport_call(self):
        with self.assertRaises(PublicationPreparationError):
            self.make_runtime()

        self.assertEqual(self.calls, [])

        print("PASS: Read-only runtime disabled before transport access")

    def test_invalid_runtime_configuration_rejected(self):
        same = self.btc_transport

        for options in (
            {"publisher_transport": None},
            {"btc_payment_transport": same,
             "doge_payment_transport": same},
            {"timeout_seconds": 0},
            {"timeout_seconds": 31},
            {"timeout_seconds": True},
            {"store_id": "../other-store"},
            {"store_id": "different-store"},
            {"expected_wallet": ""},
            {"expected_wallet": "bad\nwallet"},
        ):
            with self.subTest(options=options):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    self.make_runtime(**options)

        self.assertEqual(self.calls, [])

    def test_mutating_rpc_methods_rejected_before_transport(self):
        runtime = self.make_runtime()

        for method in (
            "sendrawtransaction",
            "fundrawtransaction",
            "signrawtransactionwithwallet",
            "createrawtransaction",
            "walletpassphrase",
            "importprivkey",
            "lockunspent",
            "generatetoaddress",
            "invalidateblock",
            "reconsiderblock",
        ):
            with self.subTest(method=method):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    runtime.publisher_rpc(method)

                for rail in ("BTC-CHAIN", "DOGE-CHAIN"):
                    with self.assertRaises(
                        PublicationPreparationError
                    ):
                        runtime.payment_rpc(rail, method)

        with self.assertRaises(PublicationPreparationError):
            runtime.payment_rpc(
                "UNKNOWN-CHAIN",
                "getblockchaininfo",
            )

        self.assertEqual(self.calls, [])

        print("PASS: All financial mutation RPC methods blocked")

    def test_provider_paths_fixed_and_invalid_identifiers_rejected(self):
        requests = []

        def provider(**kwargs):
            requests.append(kwargs)

            if kwargs["path"].endswith("/payment-methods"):
                return []

            return {
                "id": "synthetic-invoice",
                "storeId": "synthetic-store",
            }

        runtime = self.make_runtime(
            btcpay_transport=provider,
        )

        runtime.invoice("synthetic-invoice")
        runtime.payment_methods("synthetic-invoice")

        self.assertEqual(
            requests,
            [
                {
                    "timeout_seconds": 10,
                    "method": "GET",
                    "path": (
                        "/api/v1/stores/synthetic-store/"
                        "invoices/synthetic-invoice"
                    ),
                },
                {
                    "timeout_seconds": 10,
                    "method": "GET",
                    "path": (
                        "/api/v1/invoices/"
                        "synthetic-invoice/payment-methods"
                    ),
                },
            ],
        )

        for invalid in (
            "../other",
            "abc/def",
            "abc?override=true",
            "abc%2Fdef",
            "",
            None,
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    runtime.invoice(invalid)

                with self.assertRaises(
                    PublicationPreparationError
                ):
                    runtime.payment_methods(invalid)

        self.assertEqual(len(requests), 2)

        print("PASS: BTCPay runtime restricted to fixed read-only GET paths")

    def test_transport_failures_sanitized_without_retry(self):
        attempts = []

        def failing(**kwargs):
            attempts.append(kwargs)
            raise ConnectionError(
                "synthetic-private-provider-error"
            )

        runtime = self.make_runtime(
            publisher_transport=failing,
            timeout_seconds=7,
        )

        with self.assertRaises(ReadOnlyRuntimeError) as caught:
            runtime.publisher_rpc("getblockchaininfo")

        self.assertEqual(
            str(caught.exception),
            "Trusted read-only transport failed",
        )

        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["timeout_seconds"], 7)

        def missing(**kwargs):
            attempts.append(kwargs)
            raise BitcoinRPCError(-5)

        runtime = self.make_runtime(
            publisher_transport=missing
        )

        with self.assertRaises(BitcoinRPCError) as caught:
            runtime.publisher_rpc(
                "gettransaction",
                "1" * 64,
            )

        self.assertEqual(caught.exception.code, -5)
        self.assertEqual(len(attempts), 2)

        print("PASS: Bounded timeout forwarded to trusted transport")
        print("PASS: Transport failures sanitized without retry")

    def test_btc_payment_routes_to_btc_reader_only(self):
        self.setup_payment("btc")

        before = self.snapshot(self.order)

        proof = self.runtime.reverify_payment(self.order)

        self.assertEqual(proof["rail"], "BTC-CHAIN")

        routes = {item[0] for item in self.calls}

        self.assertEqual(routes, {"btcpay", "btc"})
        self.assertEqual(self.snapshot(self.order), before)

        print("PASS: BTC payment uses exact read-only chain route")

    def test_doge_payment_routes_to_doge_reader_only(self):
        self.setup_payment("doge")

        before = self.snapshot(self.order)

        proof = self.runtime.reverify_payment(self.order)

        self.assertEqual(proof["rail"], "DOGE-CHAIN")

        self.assertEqual(
            {item[0] for item in self.calls},
            {"btcpay", "doge"},
        )

        self.assertEqual(self.snapshot(self.order), before)

        print("PASS: DOGE payment uses exact read-only chain route")

    def test_wrong_payment_chain_genesis_rejected(self):
        for rail in ("btc",):
            self.setup_payment(rail)

            before = self.snapshot(self.order)

            self.fixture[3][("getblockhash", 0)] = (
                "e" * 64
            )

            with self.assertRaises(REJECTED):
                self.runtime.reverify_payment(self.order)

            self.assertEqual(
                self.snapshot(self.order),
                before,
            )

            self.assertNotIn(
                "doge",
                {item[0] for item in self.calls},
            )

        print("PASS: Wrong payment chain genesis rejected without fallback")

    def test_wrong_invoice_and_store_binding_rejected(self):
        self.setup_payment("btc")

        before = self.snapshot(self.order)

        invoice = self.fixture[1]
        expected_id = invoice["id"]

        for key, value in (
            ("id", "different-invoice"),
            ("storeId", "different-store"),
        ):
            original = invoice[key]

            def mismatched(**kwargs):
                result = deepcopy(invoice)
                result[key] = value
                return result

            runtime = self.make_runtime(
                btcpay_transport=mismatched,
            )

            with self.assertRaises(
                PublicationPreparationError
            ):
                runtime.invoice(expected_id)

            self.assertEqual(invoice[key], original)

        with self.settings(
            BTCPAY_STORE_ID="different-store"
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.runtime.invoice(expected_id)

        self.assertEqual(
            self.snapshot(self.order),
            before,
        )

        print("PASS: Exact BTCPay invoice and store binding enforced")

    def test_sui_checkpoint_uses_original_payment_binding(self):
        self.setup_payment("sui")

        before = self.snapshot(self.order)

        proof = self.runtime.reverify_payment(self.order)

        self.assertTrue(proof["checkpoint_verified"])
        self.assertTrue(proof["wallet_verified"])

        self.assertEqual(
            self.calls,
            [
                (
                    "sui",
                    {
                        "tx_digest": self.digest,
                        "recipient_address": self.recipient,
                        "minimum_amount_mist": 1000000000,
                        "require_checkpoint": True,
                    },
                    10,
                ),
            ],
        )

        self.assertEqual(
            self.snapshot(self.order),
            before,
        )

        print("PASS: SUI runtime preserves original checkpoint payment binding")

    def test_invalid_sui_checkpoint_request_rejected(self):
        runtime = self.make_runtime()

        valid = {
            "tx_digest": "A" * 43,
            "recipient_address": "0x" + "a" * 64,
            "minimum_amount_mist": 1000000000,
            "require_checkpoint": True,
        }

        for key, value in (
            ("tx_digest", "../invalid"),
            ("recipient_address", "invalid"),
            ("minimum_amount_mist", 0),
            ("minimum_amount_mist", True),
            ("require_checkpoint", False),
        ):
            with self.subTest(key=key):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    runtime.checkpoint(
                        **{**valid, key: value}
                    )

        self.assertEqual(self.calls, [])

    def test_runtime_flag_rechecked_after_construction(self):
        runtime = self.make_runtime()

        with self.settings(
            BTC_FOREVER_READONLY_RUNTIME_ENABLED=False
        ):
            for operation in (
                lambda: runtime.publisher_rpc(
                    "getblockchaininfo"
                ),
                lambda: runtime.payment_rpc(
                    "BTC-CHAIN",
                    "getblockchaininfo",
                ),
                lambda: runtime.invoice("invoice"),
                lambda: runtime.payment_methods("invoice"),
                runtime.refresh_due,
            ):
                with self.assertRaises(
                    PublicationPreparationError
                ):
                    operation()

        self.assertEqual(self.calls, [])

        print("PASS: Runtime emergency disable rechecked before readers")

    def test_runtime_refresh_integrates_fresh_payment_and_publisher_reads(self):
        attempt_before = self.ready_visible_receipt()

        results = self.runtime.refresh_due()

        self.assertEqual(
            results,
            [
                {
                    "publication_id": self.journal_id,
                    "result": "refreshed",
                },
            ],
        )

        row = self.assert_state("confirmed", True)

        self.assertIsNotNone(
            public_receipt(row.txid)
        )

        self.assertEqual(
            {item[0] for item in self.calls},
            {"btcpay", "btc", "publisher"},
        )

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [row.signed_hex],
        )

        print("PASS: Runtime composition refreshes receipt with independent readers")
        print("PASS: Runtime refresh preserves irreversible submission history")

    def test_runtime_payment_failure_revokes_without_publisher_call(self):
        attempt_before = self.ready_visible_receipt()

        self.fixture[1]["status"] = "New"

        results = self.runtime.refresh_due()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["result"], "failed")

        row = self.assert_state("confirmed", False)

        self.assertNotIn(
            "publisher",
            {item[0] for item in self.calls},
        )

        self.assertIsNone(public_receipt(row.txid))

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(self.runtime.refresh_due(), [])

        print("PASS: Runtime payment failure revokes without publication mutation RPC")

    def test_independent_automatic_refresh_gate_preserved(self):
        self.ready_visible_receipt()

        with self.settings(
            BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False
        ):
            with self.assertRaises(
                PublicationPreparationError
            ):
                self.runtime.refresh_due()

        self.assertEqual(self.calls, [])
        self.assert_state("confirmed", True)

        print("PASS: Independent automatic refresh gate preserved")

    def test_wrong_publisher_chain_revokes_existing_visibility(self):
        attempt_before = self.ready_visible_receipt()

        self.rpc.fake.chain["chain"] = "test"

        results = self.runtime.refresh_due()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["result"], "failed")

        row = self.assert_state("confirmed", False)

        self.assertIsNone(public_receipt(row.txid))

        self.assertEqual(
            self.attempt_binding(),
            attempt_before,
        )

        self.assertEqual(
            self.rpc.sends,
            [row.signed_hex],
        )

        print("PASS: Wrong publisher chain revokes without resubmission")
