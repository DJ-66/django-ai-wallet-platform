"""Independent synthetic payment reverification; PostgreSQL only."""

from copy import deepcopy

from django.test import TransactionTestCase, override_settings

from . import tests_btc_forever_authorization as authorization
from . import tests_btc_forever_payment_verification as provider
from . import tests_btc_forever_chain_verification as chain
from . import tests_btc_forever_sui_verification as sui

from .btc_forever_authorization import (
    KEY,
    fingerprint,
)

from .btc_forever_chain_verification import (
    ChainPaymentError,
    verify_btcpay_chain_report,
)

from .btc_forever_payment_verification import (
    verify_provider_report,
)

from .btc_forever_payment_reverification import (
    _PaymentReadOnlyRPC,
    reverify_authorized_payment,
)

from .btc_forever_services import BTCForeverError

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    PaymentIntent,
)


FLAGS = {
    "BTC_FOREVER_ENABLED": True,
    "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED": True,
    "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED": True,
    "BTC_FOREVER_PAYMENT_REVERIFICATION_ENABLED": True,
    "BTC_FOREVER_SUI_VERIFICATION_ENABLED": True,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
    "BTC_FOREVER_PUBLICATION_ENABLED": False,
    "BTCPAY_STORE_ID": "synthetic-store",
}


@override_settings(**FLAGS)
class PaymentReverificationTests(TransactionTestCase):

    def snapshot(self, order):
        return (
            BTCForeverOrder.objects.filter(pk=order.pk)
                .values().get(),
            PaymentIntent.objects.filter(
                pk=order.payment_intent_id
            ).values().get(),
            list(
                order.payment_claims.order_by("pk").values()
            ),
            BTCForeverPublication.objects.filter(
                order=order
            ).count(),
        )

    def btcpay_fixture(self, method="btc", authorize=True):
        order, invoice, methods = (
            provider.BTCForeverProviderTests.fixture(
                self, method
            )
        )

        rail = method.upper() + "-CHAIN"

        _, chain_methods, responses = (
            chain.BTCForeverChainTests.fixture(
                self, rail
            )
        )

        methods[0].update(chain_methods[0])

        methods[0].update({
            "amount": "0.001",
            "paymentMethodPaid": "0.001",
            "due": "0",
        })

        responses[("getblockheader", "b" * 64)][
            "confirmations"
        ] = 10000

        if authorize:
            proof = verify_btcpay_chain_report(
                order,
                invoice=invoice,
                payment_methods=methods,
                rpc=lambda *args: deepcopy(responses[args]),
                minimum_confirmations=1,
            )

            authorization.authorize_fixture(
                order, proof
            )

            order.refresh_from_db()

        return order, invoice, methods, responses

    def verify_btc(
        self,
        fixture,
        *,
        minimum_confirmations=1,
        calls=None,
    ):
        order, invoice, methods, responses = fixture

        if calls is None:
            calls = []

        def read_invoice(invoice_id):
            calls.append(("invoice", invoice_id))
            return deepcopy(invoice)

        def read_methods(invoice_id):
            calls.append(("methods", invoice_id))
            return deepcopy(methods)

        def rpc(*args):
            calls.append(args)
            return deepcopy(responses[args])

        return reverify_authorized_payment(
            order,
            invoice_reader=read_invoice,
            methods_reader=read_methods,
            chain_rpcs={
                order.payment_method.upper() + "-CHAIN": rpc
            },
            minimum_confirmations=minimum_confirmations,
        )

    def sui_fixture(self):
        from django.conf import settings

        sui.BTCForeverSuiProofTests.setUp(self)

        # Existing initial SUI attempt guards require checkout
        # and publication flags during synthetic fixture setup.
        # Enable them only inside this disposable test context.
        with self.settings(
            BTC_FOREVER_CHECKOUT_ENABLED=True,
            BTC_FOREVER_PUBLICATION_ENABLED=True,
        ):
            sui.BTCForeverSuiProofTests.begin(self)

        # Reverifying an existing payment must not require
        # checkout or publication to be enabled.
        self.assertFalse(settings.BTC_FOREVER_CHECKOUT_ENABLED)
        self.assertFalse(settings.BTC_FOREVER_PUBLICATION_ENABLED)

        response = sui.BTCForeverSuiProofTests.proof(self)

        proof = sui.BTCForeverSuiProofTests.verify(
            self,
            response=response,
        )

        authorization.BTCForeverAuthorizationTests \
            .authorize_sui_fixture(self, proof)

        self.order.refresh_from_db()

        return self.order, response

    def verify_sui(self, fixture, calls=None):
        order, response = fixture

        if calls is None:
            calls = []

        def checkpoint(**kwargs):
            calls.append(kwargs)
            return deepcopy(response)

        return reverify_authorized_payment(
            order,
            sui_checkpoint_reader=checkpoint,
        )

    @override_settings(
        BTC_FOREVER_PAYMENT_REVERIFICATION_ENABLED=False
    )
    def test_disabled_before_any_provider_or_chain_call(self):
        fixture = self.btcpay_fixture()
        calls = []

        before = self.snapshot(fixture[0])

        with self.assertRaises(BTCForeverError):
            self.verify_btc(fixture, calls=calls)

        self.assertEqual(calls, [])
        self.assertEqual(self.snapshot(fixture[0]), before)

    def test_unauthorized_order_rejected_before_any_call(self):
        fixture = self.btcpay_fixture(authorize=False)
        calls = []

        with self.assertRaises(BTCForeverError):
            self.verify_btc(fixture, calls=calls)

        self.assertEqual(calls, [])

    def test_btc_fresh_proof_preserves_payment_state(self):
        fixture = self.btcpay_fixture()
        order = fixture[0]

        before = self.snapshot(order)
        calls = []

        proof = self.verify_btc(fixture, calls=calls)

        self.assertTrue(proof["provider_verified"])
        self.assertTrue(proof["chain_verified"])
        self.assertFalse(proof["publication_authorized"])
        self.assertEqual(proof["rail"], "BTC-CHAIN")

        self.assertIn(
            ("invoice", order.payment_intent.btcpay_invoice_id),
            calls,
        )

        self.assertIn(
            ("getrawtransaction", "a" * 64, 1),
            calls,
        )

        self.assertEqual(self.snapshot(order), before)

    def test_doge_fresh_proof_uses_correct_chain(self):
        fixture = self.btcpay_fixture("doge")
        before = self.snapshot(fixture[0])

        proof = self.verify_btc(fixture)

        self.assertEqual(proof["rail"], "DOGE-CHAIN")
        self.assertTrue(proof["chain_verified"])

        self.assertEqual(self.snapshot(fixture[0]), before)

    def test_provider_invoice_store_and_status_mismatch(self):
        fixture = self.btcpay_fixture()
        before = self.snapshot(fixture[0])

        for key, value in (
            ("id", "different-invoice"),
            ("storeId", "different-store"),
            ("status", "New"),
        ):
            with self.subTest(key=key):
                changed = deepcopy(fixture[1])
                changed[key] = value

                with self.assertRaises(BTCForeverError):
                    self.verify_btc((
                        fixture[0],
                        changed,
                        fixture[2],
                        fixture[3],
                    ))

        self.assertEqual(self.snapshot(fixture[0]), before)

    def test_wrong_chain_genesis_and_confirmations_rejected(self):
        fixture = self.btcpay_fixture()

        before = self.snapshot(fixture[0])

        responses = deepcopy(fixture[3])
        responses[("getblockhash", 0)] = "0" * 64

        with self.assertRaises(ChainPaymentError):
            self.verify_btc((
                fixture[0], fixture[1],
                fixture[2], responses,
            ))

        responses = deepcopy(fixture[3])
        responses[
            ("getblockheader", "b" * 64)
        ]["confirmations"] = 1

        with self.assertRaises(ChainPaymentError):
            self.verify_btc(
                (
                    fixture[0], fixture[1],
                    fixture[2], responses,
                ),
                minimum_confirmations=2,
            )

        self.assertEqual(self.snapshot(fixture[0]), before)

    def test_substituted_payment_destination_rejected(self):
        order, invoice, methods, responses = self.btcpay_fixture()

        before = self.snapshot(order)

        methods[0]["destination"] = "different-destination"

        methods[0]["payments"][0][
            "destination"
        ] = "different-destination"

        responses[
            ("getrawtransaction", "a" * 64, 1)
        ]["vout"][0]["scriptPubKey"][
            "address"
        ] = "different-destination"

        with self.assertRaises(BTCForeverError):
            self.verify_btc((
                order, invoice, methods, responses,
            ))

        self.assertEqual(self.snapshot(order), before)

    def test_substituted_payment_outpoint_rejected(self):
        order, invoice, methods, responses = self.btcpay_fixture()

        before = self.snapshot(order)

        methods[0]["payments"][0]["id"] = (
            "a" * 64 + "-1"
        )

        responses[
            ("getrawtransaction", "a" * 64, 1)
        ]["vout"][0]["n"] = 1

        with self.assertRaises(BTCForeverError):
            self.verify_btc((
                order, invoice, methods, responses,
            ))

        self.assertEqual(self.snapshot(order), before)

    def test_same_payment_reconfirmed_in_new_block(self):
        order, invoice, methods, responses = self.btcpay_fixture()

        before = self.snapshot(order)
        replacement = "d" * 64

        responses[
            ("getrawtransaction", "a" * 64, 1)
        ]["blockhash"] = replacement

        responses[("getblockhash", 102)] = replacement

        header = responses.pop(
            ("getblockheader", "b" * 64)
        )

        header["hash"] = replacement

        responses[
            ("getblockheader", replacement)
        ] = header

        block = responses.pop(
            ("getblock", "b" * 64, 1)
        )

        block["hash"] = replacement

        responses[("getblock", replacement, 1)] = block

        proof = self.verify_btc((
            order, invoice, methods, responses,
        ))

        self.assertEqual(
            proof["payment_outputs"][0]["block_hash"],
            replacement,
        )

        self.assertEqual(self.snapshot(order), before)

    def test_sui_fresh_checkpoint_preserves_original_wallet_binding(self):
        fixture = self.sui_fixture()

        order = fixture[0]
        before = self.snapshot(order)
        calls = []

        proof = self.verify_sui(fixture, calls=calls)

        self.assertTrue(proof["wallet_verified"])
        self.assertTrue(proof["checkpoint_verified"])
        self.assertFalse(proof["publication_authorized"])

        self.assertEqual(
            calls,
            [{
                "tx_digest": self.digest,
                "recipient_address": self.recipient,
                "minimum_amount_mist": 1000000000,
                "require_checkpoint": True,
            }],
        )

        self.assertEqual(self.snapshot(order), before)

    def test_sui_checkpoint_identity_or_recipient_mismatch(self):
        fixture = self.sui_fixture()
        before = self.snapshot(fixture[0])

        for key, value in (
            ("tx_digest", "B" * 43),
            ("sender_address", "0x" + "c" * 64),
            ("recipient_address", "0x" + "d" * 64),
            ("network", "testnet"),
        ):
            with self.subTest(key=key):
                changed = deepcopy(fixture[1])
                changed["verification"][key] = value

                with self.assertRaises(BTCForeverError):
                    self.verify_sui((fixture[0], changed))

        self.assertEqual(self.snapshot(fixture[0]), before)

    def test_sui_altered_wallet_proof_binding_rejected_before_reader(self):
        fixture = self.sui_fixture()
        order = fixture[0]

        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        metadata = deepcopy(intent.metadata)

        metadata[KEY]["proof"]["message_sha256"] = "0" * 64

        metadata[KEY]["proof_sha256"] = fingerprint(
            metadata[KEY]["proof"]
        )

        PaymentIntent.objects.filter(
            pk=intent.pk
        ).update(metadata=metadata)

        calls = []

        with self.assertRaises(BTCForeverError):
            self.verify_sui(fixture, calls=calls)

        self.assertEqual(calls, [])

    def test_payment_rpc_boundary_rejects_mutating_methods(self):
        calls = []

        def forbidden(*args):
            calls.append(args)
            raise AssertionError("Unexpected RPC")

        readonly = _PaymentReadOnlyRPC(forbidden)

        for method in (
            "sendrawtransaction",
            "signrawtransactionwithwallet",
            "fundrawtransaction",
            "sendtoaddress",
            "getnewaddress",
            "lockunspent",
            "invalidateblock",
        ):
            with self.subTest(method=method):
                with self.assertRaises(BTCForeverError):
                    readonly(method)

        self.assertEqual(calls, [])

    def test_initial_provider_verifier_still_rejects_authorized_state(self):
        order, invoice, methods, _ = self.btcpay_fixture()

        before = self.snapshot(order)

        with self.assertRaises(BTCForeverError):
            verify_provider_report(
                order, invoice, methods
            )

        self.assertEqual(self.snapshot(order), before)
