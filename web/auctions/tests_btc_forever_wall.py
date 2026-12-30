"""Synthetic database fixtures only; no blockchain or payment calls."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse

from .btc_forever_contract import (
    message_digest,
    order_binding,
    payment_binding,
)
from .btc_forever_authorization import (
    KEY,
    assert_authorized,
    fingerprint,
)
from .tests_btc_forever_authorization import (
    authorize_fixture,
    chain_proof,
)
from .tests_btc_forever_payment_verification import (
    PRODUCT_KEY,
    PRICE_USD,
    SERVICE_KEY,
)
from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    PaymentIntent,
    VendingProduct,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_WALL_ENABLED=True,
    BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED=True,
    BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED=True,
    BTC_FOREVER_EXPLORER_BASE_URL="https://explorer.example",
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_PUBLICATION_ENABLED=False,
)
class BTCForeverWallTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="private-wall-buyer"
        )

        self.operator = User.objects.create_user(
            username="private-wall-operator",
            is_superuser=True,
            is_staff=True,
        )

    def publication(
        self,
        number,
        authorized=True,
        customer=False,
        **changes,
    ):
        message = f"Forever fixture {number}"
        key = uuid.uuid4()
        now = timezone.now()

        binding = order_binding(
            order_id=key,
            buyer_id=self.buyer.pk,
            message=message,
        )

        method = "btc"

        rail_binding = payment_binding(
            key, self.buyer.pk, message, method
        )

        product, _ = VendingProduct.objects.get_or_create(
            product_key=PRODUCT_KEY,
            defaults={
                "seller": self.operator,
                "display_name": "BTC Forever wall fixture",
                "price_usd": PRICE_USD,
                "fulfillment_type": SERVICE_KEY,
                "mode": "pay",
                "settlement_mode": "platform",
            },
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            vending_product=product,
            purpose="platform_service",
            status="settled",
            amount=PRICE_USD,
            currency="USD",
            settlement_source="btcpay",
            btcpay_invoice_id=f"wall-fixture-{key}",
            paid_at=now,
            metadata={
                "service": SERVICE_KEY,
                "payment_method": method,
                "btc_forever_order_id": str(key),
                "binding_sha256": binding,
                "payment_binding_sha256": rail_binding,
            },
        )

        order = BTCForeverOrder.objects.create(
            id=key,
            buyer=self.buyer,
            reviewer=self.operator,
            message=message,
            binding_sha256=binding,
            approved_binding_sha256=binding,
            payment_binding_sha256=rail_binding,
            payment_method=method,
            payment_intent=intent,
            price_usd=PRICE_USD,
            consented_at=now,
            reviewed_at=now,
            status="payment_review",
        )

        if customer:
            order.reviewer = None
            order.reviewed_at = None
            order.approved_binding_sha256 = ""
            order.customer_authorized_at = now
            order.customer_authorized_binding_sha256 = binding

            order.save(update_fields=[
                "reviewer",
                "reviewed_at",
                "approved_binding_sha256",
                "customer_authorized_at",
                "customer_authorized_binding_sha256",
            ])

        if authorized:
            identity = f"{number + 100000:064x}-0"

            authorize_fixture(
                order, chain_proof(order, [identity])
            )

            order.refresh_from_db()
            assert_authorized(order)
        else:
            # Deliberately incomplete authorization fixture:
            # a reported payment must not become a receipt.
            order.paid_at = now

        order.status = "confirmed"

        order.save(update_fields=[
            "status", "paid_at", "updated_at",
        ])

        values = {
            "order": order,
            "network": "main",
            "binding_sha256": binding,
            "message_sha256": message_digest(message),
            "txid": f"{number:064x}",
            "signed_hex": "private-signed-transaction-fixture",
            "status": "confirmed",
            "op_return_vout": 1,
            "block_height": 1000000 + number,
            "block_hash": f"{number + 10000:064x}",
            "block_transaction_count": 4111,
            "block_tx_index": 1,
            "confirmations": 1,
            "verified_at": now,
            "visible": True,
        }

        values.update(changes)

        return BTCForeverPublication.objects.create(**values)

    def test_customer_authorized_wall_and_receipt(self):
        legacy = self.publication(601)
        direct = self.publication(602, customer=True)

        direct.order.refresh_from_db()

        self.assertIsNone(direct.order.reviewer_id)
        self.assertIsNone(direct.order.reviewed_at)

        assert_authorized(direct.order)

        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            [
                row["txid"]
                for row in response.context["btc_wall_rows"]
            ],
            [direct.txid, legacy.txid],
        )

        receipt = self.client.get(reverse(
            "btc_forever_receipt",
            kwargs={"txid": direct.txid},
        ))

        self.assertContains(receipt, direct.order.message)

        for private in (
            "private-wall-buyer",
            "private-wall-operator",
            "private-signed-transaction-fixture",
            str(direct.order_id),
            direct.order.payment_intent.btcpay_invoice_id,
            direct.order.customer_authorized_binding_sha256,
        ):
            self.assertNotContains(receipt, private)

    def test_customer_authorization_binding_tamper_hidden(self):
        publication = self.publication(603, customer=True)

        BTCForeverOrder.objects.filter(
            pk=publication.order_id
        ).update(
            customer_authorized_binding_sha256="0" * 64
        )

        self.assert_publication_hidden(publication)

    def test_customer_missing_authorization_hidden(self):
        publication = self.publication(604, customer=True)

        BTCForeverOrder.objects.filter(
            pk=publication.order_id
        ).update(
            customer_authorized_at=None
        )

        self.assert_publication_hidden(publication)

    def test_customer_mixed_operator_approval_hidden(self):
        publication = self.publication(605, customer=True)

        BTCForeverOrder.objects.filter(
            pk=publication.order_id
        ).update(
            reviewer=self.operator,
            reviewed_at=timezone.now(),
            approved_binding_sha256=(
                publication.order.binding_sha256
            ),
        )

        self.assert_publication_hidden(publication)

    def test_customer_unverified_payment_hidden(self):
        publication = self.publication(
            606,
            customer=True,
            authorized=False,
        )

        self.assert_publication_hidden(publication)

    def test_guest_wall_pagination_and_order(self):
        for number in range(1, 52):
            self.publication(number)

        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(response.status_code, 200)

        rows = response.context["btc_wall_rows"]

        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["message"], "Forever fixture 51")

        second = self.client.get(
            reverse("btc_forever"),
            {"wall_page": 2},
        )

        self.assertEqual(
            len(second.context["btc_wall_rows"]), 1
        )
        self.assertEqual(
            second.context["btc_wall_rows"][0]["message"],
            "Forever fixture 1",
        )

    def test_invalid_receipt_does_not_consume_page_slot(self):
        for number in range(1, 52):
            self.publication(number)

        self.publication(
            206,
            message_sha256="0" * 64,
        )

        self.publication(207, authorized=False)

        first = self.client.get(reverse("btc_forever"))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.context["btc_wall_rows"]), 50)
        self.assertEqual(first.context["btc_wall_pages"], 2)

        self.assertEqual(
            first.context["btc_wall_rows"][0]["message"],
            "Forever fixture 51",
        )

        self.assertEqual(
            first.context["btc_wall_rows"][-1]["message"],
            "Forever fixture 2",
        )

        last = self.client.get(
            reverse("btc_forever"),
            {"wall_page": 999},
        )

        self.assertEqual(last.context["btc_wall_page"], 2)
        self.assertEqual(len(last.context["btc_wall_rows"]), 1)

        self.assertEqual(
            last.context["btc_wall_rows"][0]["message"],
            "Forever fixture 1",
        )

    def test_guest_receipt_privacy_and_explorer_links(self):
        p = self.publication(100)

        response = self.client.get(reverse(
            "btc_forever_receipt",
            kwargs={"txid": p.txid},
        ))

        self.assertContains(response, "Forever fixture 100")
        self.assertContains(response, "4111")
        self.assertContains(response, f"/tx/{p.txid}")
        self.assertContains(response, f"/block/{p.block_hash}")

        for private in (
            "private-wall-buyer",
            "private-wall-operator",
            "private-signed-transaction-fixture",
            str(p.order_id),
            p.order.payment_intent.btcpay_invoice_id,
            f"{100100:064x}-0",
        ):
            self.assertNotContains(response, private)

    def test_excludes_hidden_regtest_reorg_and_unverified(self):
        self.publication(201, network="regtest")
        self.publication(202, status="reorg")
        self.publication(203, visible=False)
        self.publication(204, verified_at=None)
        self.publication(205, confirmations=0)
        self.publication(206, message_sha256="0" * 64)

        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(
            response.context["btc_wall_rows"], []
        )

        for number in range(201, 207):
            response = self.client.get(reverse(
                "btc_forever_receipt",
                kwargs={"txid": f"{number:064x}"},
            ))
            self.assertEqual(response.status_code, 404)

    @override_settings(BTC_FOREVER_WALL_ENABLED=False)
    def test_wall_disabled(self):
        p = self.publication(301)

        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(
            response.context["btc_wall_rows"], []
        )

        response = self.client.get(reverse(
            "btc_forever_receipt",
            kwargs={"txid": p.txid},
        ))

        self.assertEqual(response.status_code, 404)

    def test_localized_guest_receipts(self):
        p = self.publication(401)

        for lang, label in (
            ("en", "Transaction ID"),
            ("es", "ID de transacción"),
            ("pt", "ID da transação"),
        ):
            response = self.client.get(reverse(
                "btc_forever_receipt",
                kwargs={"txid": p.txid},
            ), {"lang": lang})

            self.assertEqual(response.status_code, 200)
            self.assertContains(response, label)
            self.assertContains(response, p.order.message)

    def test_existing_404_redirect_behavior_preserved(self):
        from types import SimpleNamespace
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from core.fanz_404_redirect import Fanz404RedirectMiddleware

        factory = RequestFactory()

        middleware = Fanz404RedirectMiddleware(
            lambda request: HttpResponseNotFound("Missing")
        )

        ordinary = factory.get("/ordinary-missing-page/")
        response = middleware(ordinary)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://fanz.to/auctions/tag/404/",
        )

        destination = factory.get("/auctions/tag/404/")

        self.assertEqual(
            middleware(destination).status_code, 404
        )

        receipt = factory.get("/BTC/receipt/missing/")
        receipt.resolver_match = SimpleNamespace(
            view_name="btc_forever_receipt"
        )

        self.assertEqual(
            middleware(receipt).status_code, 404
        )

    def assert_publication_hidden(self, publication):
        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(response.status_code, 200)

        self.assertNotIn(
            publication.txid,
            [row["txid"] for row in
             response.context["btc_wall_rows"]],
        )

        receipt = self.client.get(reverse(
            "btc_forever_receipt",
            kwargs={"txid": publication.txid},
        ))

        self.assertEqual(receipt.status_code, 404)

    def test_confirmed_publication_requires_authorization(self):
        valid = self.publication(501)
        missing_record = self.publication(
            502, authorized=False
        )
        missing_intent = self.publication(503)

        BTCForeverOrder.objects.filter(
            pk=missing_intent.order_id
        ).update(payment_intent=None)

        self.assert_publication_hidden(missing_record)
        self.assert_publication_hidden(missing_intent)

        response = self.client.get(reverse("btc_forever"))

        self.assertEqual(
            [row["txid"] for row in
             response.context["btc_wall_rows"]],
            [valid.txid],
        )

    def test_malformed_or_tampered_authorization_hidden(self):
        bad_digest = self.publication(511)
        bad_binding = self.publication(512)
        malformed = self.publication(513)

        intent = bad_digest.order.payment_intent
        metadata = dict(intent.metadata)
        metadata[KEY]["proof_sha256"] = "0" * 64

        PaymentIntent.objects.filter(pk=intent.pk).update(
            metadata=metadata
        )

        intent = bad_binding.order.payment_intent
        metadata = dict(intent.metadata)
        proof = metadata[KEY]["proof"]
        proof["order_id"] = str(uuid.uuid4())

        # A recomputed fingerprint cannot legitimize
        # an authorization belonging to another order.
        metadata[KEY]["proof_sha256"] = fingerprint(proof)

        PaymentIntent.objects.filter(pk=intent.pk).update(
            metadata=metadata
        )

        PaymentIntent.objects.filter(
            pk=malformed.order.payment_intent_id
        ).update(metadata=["not-an-authorization-record"])

        for publication in (
            bad_digest, bad_binding, malformed
        ):
            self.assert_publication_hidden(publication)

    def test_exact_durable_payment_claims_required(self):
        missing = self.publication(521)
        mismatched = self.publication(522)
        extra = self.publication(523)

        missing.order.payment_claims.all().delete()

        mismatched.order.payment_claims.update(
            external_id="f" * 64 + "-0"
        )

        extra.order.payment_claims.create(
            rail="BTC-CHAIN",
            external_id="e" * 64 + "-0",
        )

        for publication in (
            missing, mismatched, extra
        ):
            self.assert_publication_hidden(publication)

    def test_payment_intent_settlement_and_owner_required(self):
        unsettled = self.publication(531)
        unpaid = self.publication(532)
        wrong_owner = self.publication(533)

        PaymentIntent.objects.filter(
            pk=unsettled.order.payment_intent_id
        ).update(status="processing")

        PaymentIntent.objects.filter(
            pk=unpaid.order.payment_intent_id
        ).update(paid_at=None)

        PaymentIntent.objects.filter(
            pk=wrong_owner.order.payment_intent_id
        ).update(user=self.operator)

        for publication in (
            unsettled, unpaid, wrong_owner
        ):
            self.assert_publication_hidden(publication)

    def test_public_read_uses_stored_proof_without_payment_calls(self):
        publication = self.publication(541)
        order = publication.order

        intent = PaymentIntent.objects.get(
            pk=order.payment_intent_id
        )

        original_metadata = intent.metadata
        original_status = intent.status

        original_claims = list(
            order.payment_claims.order_by("pk")
            .values_list("rail", "external_id")
        )

        module = "auctions.btc_forever_authorization"

        with patch(
            module + ".get_invoice",
            side_effect=AssertionError("Payment provider called"),
        ) as invoice, patch(
            module + ".get_invoice_payment_methods",
            side_effect=AssertionError("Payment provider called"),
        ) as methods, patch(
            module + ".verify_btcpay_chain_report",
            side_effect=AssertionError("Blockchain verifier called"),
        ) as verifier:

            wall = self.client.get(reverse("btc_forever"))

            self.assertContains(
                wall, publication.order.message
            )

            receipt = self.client.get(reverse(
                "btc_forever_receipt",
                kwargs={"txid": publication.txid},
            ))

            self.assertEqual(receipt.status_code, 200)

            invoice.assert_not_called()
            methods.assert_not_called()
            verifier.assert_not_called()

        intent.refresh_from_db()
        order.refresh_from_db()

        self.assertEqual(intent.metadata, original_metadata)
        self.assertEqual(intent.status, original_status)
        self.assertEqual(order.status, "confirmed")

        self.assertEqual(
            list(order.payment_claims.order_by("pk")
                 .values_list("rail", "external_id")),
            original_claims,
        )

