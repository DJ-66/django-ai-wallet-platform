"""Synthetic verification evidence; no external payment requests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import close_old_connections, connection
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.contrib.auth import get_user_model

from . import tests_btc_forever_payment_verification as fixtures
from . import tests_btc_forever_sui_verification as sui_fixtures

from .btc_forever_authorization import (
    KEY,
    assert_authorized,
    authorize_btcpay,
    authorize_sui,
)

from .btc_forever_services import BTCForeverError
from .sui_payment_services import SuiPaymentSettlementError
from .models import (
    BTCForeverOrder,
    BTCForeverPaymentClaim,
    PaymentIntent,
)


MODULE = "auctions.btc_forever_authorization"

OUTPUT = "a" * 64 + "-0"
SECOND = "b" * 64 + "-0"

FLAGS = {
    "BTC_FOREVER_ENABLED": True,
    "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED": True,
    "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED": True,
    "BTC_FOREVER_SUI_VERIFICATION_ENABLED": True,
    "BTC_FOREVER_CHECKOUT_ENABLED": False,
    "BTC_FOREVER_PUBLICATION_ENABLED": False,
}


def chain_proof(order, identities=None):
    identities = identities or [OUTPUT]

    return {
        "order_id": str(order.pk),
        "intent_id": order.payment_intent_id,
        "binding_sha256": order.binding_sha256,
        "payment_binding_sha256":
            order.payment_binding_sha256,
        "invoice_id":
            order.payment_intent.btcpay_invoice_id,
        "rail": order.payment_method.upper() + "-CHAIN",
        "provider_verified": True,
        "chain_verified": True,
        "publication_authorized": False,
        "payment_ids": identities,
        "payment_outputs": [
            {"payment_id": identity}
            for identity in identities
        ],
    }


def authorize_fixture(order, proof=None):
    with patch(
        MODULE + ".get_invoice",
        return_value={},
    ), patch(
        MODULE + ".get_invoice_payment_methods",
        return_value=[],
    ), patch(
        MODULE + ".verify_btcpay_chain_report",
        return_value=(
            chain_proof(order)
            if proof is None
            else proof
        ),
    ):
        return authorize_btcpay(
            order_id=order.pk,
            rpc=None,
        )


@override_settings(**FLAGS)
class BTCForeverAuthorizationTests(TestCase):

    def fixture(self, method="btc"):
        order, _, _ = (
            fixtures.BTCForeverProviderTests.fixture(
                self, method
            )
        )

        return order

    def test_btc_authorized_with_durable_claim(self):
        order = self.fixture()

        record = authorize_fixture(order)

        order.refresh_from_db()

        self.assertEqual(order.status, "paid")
        self.assertIsNotNone(order.paid_at)

        self.assertEqual(
            order.payment_claims.count(), 1
        )

        claim = order.payment_claims.get()

        self.assertEqual(claim.rail, "BTC-CHAIN")
        self.assertEqual(claim.external_id, OUTPUT)

        self.assertEqual(
            assert_authorized(order), record
        )

    def test_doge_authorized_with_durable_claim(self):
        order = self.fixture("doge")

        authorize_fixture(order)

        order.refresh_from_db()

        self.assertEqual(order.status, "paid")
        self.assertEqual(
            order.payment_claims.get().rail,
            "DOGE-CHAIN",
        )

    def test_repeated_authorization_is_idempotent(self):
        order = self.fixture()

        first = authorize_fixture(order)

        with patch(
            MODULE + ".get_invoice"
        ) as provider:
            second = authorize_btcpay(
                order_id=order.pk,
                rpc=None,
            )

            provider.assert_not_called()

        self.assertEqual(first, second)

        self.assertEqual(
            order.payment_claims.count(), 1
        )

    def test_unverified_payment_never_authorized(self):
        order = self.fixture()

        proof = chain_proof(order)
        proof["chain_verified"] = False

        with self.assertRaises(BTCForeverError):
            authorize_fixture(order, proof)

        order.refresh_from_db()

        self.assertEqual(order.status, "payment_review")
        self.assertIsNone(order.paid_at)
        self.assertEqual(order.payment_claims.count(), 0)

    def test_duplicate_output_rolls_back_all_claims(self):
        first = self.fixture()
        second = self.fixture()

        authorize_fixture(
            first,
            chain_proof(first, [SECOND]),
        )

        with self.assertRaises(BTCForeverError):
            authorize_fixture(
                second,
                chain_proof(
                    second,
                    [OUTPUT, SECOND],
                ),
            )

        second.refresh_from_db()

        self.assertEqual(
            second.status, "payment_review"
        )

        self.assertIsNone(second.paid_at)
        self.assertEqual(
            second.payment_claims.count(), 0
        )

        self.assertFalse(
            BTCForeverPaymentClaim.objects.filter(
                rail="BTC-CHAIN",
                external_id=OUTPUT,
            ).exists()
        )

    def test_modified_authorization_proof_rejected(self):
        order = self.fixture()

        authorize_fixture(order)

        order.refresh_from_db()
        intent = order.payment_intent

        metadata = intent.metadata
        metadata[KEY]["proof"]["chain_verified"] = False

        intent.metadata = metadata
        intent.save(update_fields=["metadata"])

        order.refresh_from_db()

        with self.assertRaises(BTCForeverError):
            assert_authorized(order)

    @override_settings(
        BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED=False
    )
    def test_disabled_authorization_makes_no_provider_calls(self):
        order = self.fixture()

        with patch(
            MODULE + ".get_invoice"
        ) as provider:

            with self.assertRaises(BTCForeverError):
                authorize_btcpay(
                    order_id=order.pk,
                    rpc=None,
                )

            provider.assert_not_called()

    def prepare_sui(self):
        sui_fixtures.BTCForeverSuiProofTests.setUp(self)

        return {
            "order_id": str(self.order.pk),
            "intent_id": str(self.intent.pk),
            "binding_sha256": self.order.binding_sha256,
            "payment_binding_sha256":
                self.order.payment_binding_sha256,
            "network": "mainnet",
            "tx_digest": self.digest,
            "payer_address": self.payer,
            "wallet_verified": True,
            "checkpoint_verified": True,
            "publication_authorized": False,
        }

    def authorize_sui_fixture(self, proof):
        with patch(
            MODULE + ".verify_sui_order",
            return_value=proof,
        ):
            return authorize_sui(
                buyer=self.buyer,
                order_id=self.order.pk,
                tx_digest=self.digest,
                payer_address=self.payer,
                signature="synthetic-signature",
            )

    def test_sui_atomic_settlement_and_idempotency(self):
        proof = self.prepare_sui()

        first = self.authorize_sui_fixture(proof)
        second = self.authorize_sui_fixture(proof)

        self.assertEqual(first, second)

        self.intent.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(self.intent.status, "settled")
        self.assertEqual(self.order.status, "paid")

        self.assertEqual(
            self.intent.settlement_reference,
            self.digest,
        )

        self.assertEqual(
            self.order.payment_claims.count(), 1
        )

        self.assertEqual(
            self.order.payment_claims.get().rail,
            "SUI-MAINNET",
        )

    def test_sui_cross_product_replay_rolls_back(self):
        proof = self.prepare_sui()

        PaymentIntent.objects.create(
            user=self.buyer,
            purpose="platform_service",
            amount="7.00",
            settlement_source="sui",
            settlement_reference=self.digest,
            status="settled",
        )

        with self.assertRaises(SuiPaymentSettlementError):
            self.authorize_sui_fixture(proof)

        self.order.refresh_from_db()
        self.intent.refresh_from_db()

        self.assertEqual(
            self.order.status, "awaiting_payment"
        )

        self.assertEqual(self.intent.status, "created")

        self.assertIsNone(self.order.paid_at)
        self.assertIsNone(self.intent.paid_at)

        self.assertEqual(
            self.order.payment_claims.count(), 0
        )

    def test_foreign_sui_buyer_is_rejected(self):
        proof = self.prepare_sui()

        other = get_user_model().objects.create_user(
            username="foreign-authorization-buyer"
        )

        with patch(
            MODULE + ".verify_sui_order",
            return_value=proof,
        ) as verifier:

            with self.assertRaises(BTCForeverError):
                authorize_sui(
                    buyer=other,
                    order_id=self.order.pk,
                    tx_digest=self.digest,
                    payer_address=self.payer,
                    signature="synthetic-signature",
                )

            verifier.assert_not_called()


    def test_cached_payment_intent_is_refreshed(self):
        order = self.fixture()

        with patch(
            MODULE + ".get_invoice",
            return_value={},
        ), patch(
            MODULE + ".get_invoice_payment_methods",
            return_value=[],
        ), patch(
            MODULE + ".verify_btcpay_chain_report",
            side_effect=lambda order, **kwargs:
                chain_proof(order),
        ):
            record = authorize_btcpay(
                order_id=order.pk,
                rpc=None,
            )

        order.refresh_from_db()

        self.assertEqual(order.status, "paid")
        self.assertEqual(
            order.payment_claims.count(), 1
        )

        self.assertEqual(
            assert_authorized(order), record
        )



@override_settings(**FLAGS)
class BTCForeverAuthorizationConcurrencyTests(
    TransactionTestCase
):

    def test_concurrent_duplicate_output_claim(self):
        self.assertEqual(
            connection.vendor, "postgresql"
        )

        first, _, _ = (
            fixtures.BTCForeverProviderTests.fixture(self)
        )

        second, _, _ = (
            fixtures.BTCForeverProviderTests.fixture(self)
        )

        barrier = Barrier(2)

        def worker(order_id):
            close_old_connections()

            try:
                barrier.wait(timeout=15)

                authorize_btcpay(
                    order_id=order_id,
                    rpc=None,
                )

                return "authorized"

            except BTCForeverError as exc:
                print("AUTHORIZATION_REJECTION:", str(exc), flush=True)
                if str(exc) != "Blockchain payment already claimed":
                    raise
                return "rejected"

            finally:
                close_old_connections()

        with patch(
            MODULE + ".get_invoice",
            return_value={},
        ), patch(
            MODULE + ".get_invoice_payment_methods",
            return_value=[],
        ), patch(
            MODULE + ".verify_btcpay_chain_report",
            side_effect=lambda order, **kwargs:
                chain_proof(order),
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(
                    worker,
                    [first.pk, second.pk],
                ))

        self.assertCountEqual(
            results, ["authorized", "rejected"]
        )

        self.assertEqual(
            BTCForeverPaymentClaim.objects.filter(
                rail="BTC-CHAIN",
                external_id=OUTPUT,
            ).count(),
            1,
        )

        self.assertEqual(
            BTCForeverOrder.objects.filter(
                pk__in=[first.pk, second.pk],
                status="paid",
            ).count(),
            1,
        )
