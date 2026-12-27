import io
import tempfile
from decimal import Decimal

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from .coin_bakery_services import (
    CoinBakeryError, PRODUCT_KEY, SERVICE_KEY,
    create_bakery_order,
)
from .models import (
    CoinBakeryOrder, EconomyAsset, PaymentIntent,
    UserProfile, VendingProduct,
)
from .payment_services import (
    PaymentFulfillmentError, fulfill_payment_intent,
)


class BakeryOrderTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        options = override_settings(
            MEDIA_ROOT=directory.name,
            MEDIA_URL="/media/",
            COIN_BAKERY_CREATION_ENABLED=True,
            COIN_BAKERY_PUBLIC_MEDIA_ORIGIN="https://fanz.to",
        )
        options.enable()
        self.addCleanup(options.disable)

        User = get_user_model()
        self.buyer = User.objects.create_user(username="bakery-buyer")
        seller = User.objects.create_user(username="bakery-seller")

        profile, _ = UserProfile.objects.get_or_create(user=seller)
        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])

        VendingProduct.objects.create(
            product_key=PRODUCT_KEY,
            seller=seller,
            display_name="Custom SUI Alt/Meme Coin",
            price_usd=Decimal("20.00"),
            fulfillment_type=SERVICE_KEY,
        )

    def artwork(self):
        raw = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(raw, "PNG")
        return SimpleUploadedFile(
            "coin.png", raw.getvalue(), content_type="image/png",
        )

    def order(self, method="sui", suffix="A"):
        return create_bakery_order(
            buyer=self.buyer,
            name=f"Test Coin {suffix}",
            symbol=f"TEST{suffix}",
            description="Website https://fanz.to/FNR/",
            recipient_address="0x" + "3" * 64,
            payment_method=method,
            artwork=self.artwork(),
        )

    def test_three_external_rails(self):
        for method, source in (
            ("sui", "sui"), ("btc", "btcpay"), ("doge", "btcpay"),
        ):
            with self.subTest(method=method):
                order = self.order(method, method.upper())
                intent = order.payment_intent

                self.assertEqual(intent.amount, Decimal("20.00"))
                self.assertEqual(intent.settlement_source, source)
                self.assertEqual(intent.status, "created")
                self.assertEqual(order.asset.genesis_supply_base_units,
                                 21_000_000_000_000)
                self.assertEqual(order.asset.decimals, 6)
                self.assertIsNone(order.asset.founder_account_id)
                self.assertTrue(order.image.name.startswith("coin_bakery/"))
                self.assertTrue(order.image_url.startswith("https://"))

    def test_credits_rejected_without_order(self):
        with self.assertRaises(CoinBakeryError):
            self.order("credits")

        self.assertEqual(CoinBakeryOrder.objects.count(), 0)
        self.assertEqual(PaymentIntent.objects.count(), 0)

    @override_settings(COIN_BAKERY_CREATION_ENABLED=False)
    def test_creation_disabled(self):
        with self.assertRaises(CoinBakeryError):
            self.order()

        self.assertEqual(CoinBakeryOrder.objects.count(), 0)

    def test_duplicate_coin_reservation_rejected(self):
        self.order()

        with self.assertRaises(CoinBakeryError):
            self.order()

        self.assertEqual(CoinBakeryOrder.objects.count(), 1)
        self.assertEqual(EconomyAsset.objects.count(), 1)
        self.assertEqual(PaymentIntent.objects.count(), 1)

    def settle(self, order):
        intent = order.payment_intent
        intent.status = "settled"
        intent.paid_at = timezone.now()
        intent.settlement_reference = "isolated-fixture-digest"
        if intent.settlement_source == "btcpay":
            intent.btcpay_invoice_id = "isolated-fixture-invoice"
        intent.save()
        return intent

    def test_paid_order_idempotency_and_deferred_publication(self):
        order = self.order("btc")
        intent = self.settle(order)

        for _ in range(2):
            result, fulfilled = fulfill_payment_intent(intent.pk)
            self.assertFalse(fulfilled)
            self.assertEqual(result.status, "settled")

        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_PAID)
        self.assertIsNotNone(order.paid_at)
        self.assertIsNone(order.published_at)
        self.assertIsNone(order.asset.coin_type)

    def test_tampered_binding_rejected(self):
        order = self.order("btc")
        intent = self.settle(order)

        intent.metadata["binding_sha256"] = "0" * 64
        intent.save(update_fields=["metadata"])

        with self.assertRaises(PaymentFulfillmentError):
            fulfill_payment_intent(intent.pk)

        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_AWAITING)

    @override_settings(COIN_BAKERY_V2_ENABLED=True)
    def test_new_storefront_and_order_submission(self):
        from django.conf import settings as locale_settings
        self.client.defaults["HTTP_ACCEPT_LANGUAGE"] = "en"
        self.client.cookies[locale_settings.LANGUAGE_COOKIE_NAME] = "en"
        from django.urls import reverse

        self.client.force_login(self.buyer)
        page = self.client.get(reverse("sui_coin_bakery"))

        self.assertContains(page, "Custom SUI Alt/Meme Coin")
        self.assertContains(page, "21 million coins")
        self.assertContains(page, 'id="bakery-artwork"')
        self.assertNotContains(page, 'name="wanted_handle"')
        self.assertNotContains(page, "FREE matching custom meme coin")

        response = self.client.post(reverse("coin_bakery_start"), {
            "name": "Independent Coin",
            "symbol": "IND",
            "description": "Community https://fanz.to/",
            "recipient_address": "0x" + "3" * 64,
            "payment_method": "btc",
            "artwork": self.artwork(),
        })

        order = CoinBakeryOrder.objects.get(buyer=self.buyer)
        self.assertRedirects(response, reverse(
            "coin_bakery_order", args=[order.pk]
        ))

    def test_foreign_order_not_accessible(self):
        from django.urls import reverse

        order = self.order()
        other = get_user_model().objects.create_user(username="different-buyer")
        self.client.force_login(other)

        url = reverse("coin_bakery_order", args=[order.pk])

        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://fanz.to/auctions/tag/404/",
        )

        # Verify the underlying authorization independently of
        # FANZ's existing global 404 presentation middleware.
        from django.conf import settings
        from django.test import Client

        middleware = [
            item for item in settings.MIDDLEWARE
            if item != "core.fanz_404_redirect.Fanz404RedirectMiddleware"
        ]

        with override_settings(MIDDLEWARE=middleware):
            direct_client = Client()
            direct_client.force_login(other)
            self.assertEqual(direct_client.get(url).status_code, 404)

        self.assertEqual(self.client.post(reverse(
            "coin_bakery_prepare", args=[order.pk]
        )).status_code, 404)

    def test_prepare_reuses_bound_intent(self):
        from django.urls import reverse
        from unittest.mock import patch

        order = self.order("btc")
        self.client.force_login(self.buyer)

        with patch(
            "auctions.coin_bakery_views.prepare_vending_checkout",
            return_value=order.payment_intent,
        ) as prepare:
            for _ in range(2):
                response = self.client.post(reverse(
                    "coin_bakery_prepare", args=[order.pk]
                ))
                self.assertEqual(response.status_code, 302)

            self.assertEqual(prepare.call_count, 2)
            for call in prepare.call_args_list:
                self.assertEqual(
                    call.kwargs["payment_intent"].pk,
                    order.payment_intent_id,
                )

        self.assertEqual(PaymentIntent.objects.count(), 1)

    @override_settings(COIN_BAKERY_SUI_CHECKOUT_ENABLED=False)
    def test_sui_payment_gate(self):
        from django.urls import reverse
        from unittest.mock import patch

        order = self.order()
        self.client.force_login(self.buyer)

        with patch(
            "auctions.coin_bakery_views.prepare_vending_checkout",
        ) as prepare:
            self.client.post(reverse(
                "coin_bakery_prepare", args=[order.pk]
            ))
            prepare.assert_not_called()

    @override_settings(COIN_BAKERY_V2_ENABLED=True)
    def test_legacy_new_coin_reservations_blocked(self):
        from .founder_cart_services import (
            FounderCartError, create_founder_vending_reservation,
        )

        for params in (
            {"checkout_origin": "sui"},
            {"sui_recipient_address": "0x" + "3" * 64},
        ):
            with self.assertRaises(FounderCartError):
                create_founder_vending_reservation(
                    purchaser=self.buyer,
                    wanted_handle="zzxv",
                    budget_credits=250,
                    **params,
                )


    def test_unproven_sui_settlement_cannot_create_paid_order(self):
        order = self.order()
        intent = self.settle(order)
        with self.assertRaises(PaymentFulfillmentError):
            fulfill_payment_intent(intent.pk)
        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_AWAITING)

    @override_settings(COIN_BAKERY_SUI_CHECKOUT_ENABLED=True)
    def test_verified_sui_receipt_and_rejected_proofs(self):
        from datetime import timedelta
        from unittest.mock import patch
        from .coin_bakery_services import (
            begin_bakery_sui_attempt, verify_bakery_sui_order,
        )
        from .sui_payment_services import SuiPaymentSettlementError

        order = self.order()
        intent = order.payment_intent
        now = timezone.now()
        payer = "0x" + "4" * 64
        recipient = "0x" + "5" * 64
        digest = "A" * 44

        intent.metadata.update({
            "sui_recipient_address": recipient,
            "sui_required_mist": "1000000000",
            "sui_quoted_at": (now - timedelta(minutes=1)).isoformat(),
            "sui_quote_expires_at": (now + timedelta(minutes=10)).isoformat(),
        })
        intent.save(update_fields=["metadata"])

        begin_bakery_sui_attempt(
            buyer=self.buyer,
            order_id=order.pk,
            payer_address=payer,
        )

        with self.assertRaises(CoinBakeryError):
            begin_bakery_sui_attempt(
                buyer=self.buyer,
                order_id=order.pk,
                payer_address=payer,
            )

        verification = {
            "network": "mainnet",
            "tx_digest": digest,
            "sender_address": payer,
            "recipient_address": recipient,
            "coin_type": "0x2::sui::SUI",
            "success": True,
            "sufficient": True,
            "received_mist": "1000000000",
            "checkpoint_timestamp_ms": str(int(
                (timezone.now() + timedelta(seconds=1)).timestamp() * 1000
            )),
        }

        def verify_order():
            return verify_bakery_sui_order(
                buyer=self.buyer,
                order_id=order.pk,
                tx_digest=digest,
                payer_address=payer,
                signature="fixture-signature",
            )

        with patch(
            "auctions.sui_adapter.verify_personal_message",
            return_value={"valid": True, "signer_address": payer},
        ) as signer, patch(
            "auctions.sui_payment_services.verify_sui_payment",
        ) as payment:
            for invalid in (
                {"sender_address": recipient},
                {"checkpoint_timestamp_ms": "1"},
                {"checkpoint_timestamp_ms": None},
                {"coin_type": "invalid"},
            ):
                payment.return_value = {
                    "verification": {**verification, **invalid}
                }
                with self.assertRaises(SuiPaymentSettlementError):
                    verify_order()
                intent.refresh_from_db()
                self.assertEqual(intent.status, "created")

            signer.return_value = {"valid": False}

            with self.assertRaises(CoinBakeryError):
                verify_order()

            signer.return_value = {
                "valid": True, "signer_address": payer,
            }

            payment.return_value = {"verification": verification}
            result, changed = verify_order()
            self.assertTrue(changed)
            self.assertEqual(result.status, "settled")

            self.assertTrue(
                payment.call_args.kwargs["require_checkpoint"]
            )

            result, changed = verify_order()
            self.assertFalse(changed)

        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_PAID)
        self.assertIsNone(order.published_at)
        self.assertIsNone(order.asset.coin_type)

    @override_settings(COIN_BAKERY_SUI_CHECKOUT_ENABLED=True)
    def test_bakery_http_preflight_and_recovery(self):
        from django.conf import settings as locale_settings
        self.client.defaults["HTTP_ACCEPT_LANGUAGE"] = "en"
        self.client.cookies[locale_settings.LANGUAGE_COOKIE_NAME] = "en"
        from datetime import timedelta
        from django.urls import reverse
        from unittest.mock import patch

        order = self.order()
        intent = order.payment_intent
        payer = "0x" + "4" * 64
        recipient = "0x" + "5" * 64
        now = timezone.now()

        intent.metadata.update({
            "sui_recipient_address": recipient,
            "sui_required_mist": "1000000000",
            "sui_quoted_at": (now - timedelta(minutes=1)).isoformat(),
            "sui_quote_expires_at": (now + timedelta(minutes=10)).isoformat(),
        })
        intent.save(update_fields=["metadata"])

        begin = reverse("coin_bakery_sui_begin", args=[order.pk])
        message = reverse("coin_bakery_sui_message", args=[order.pk])
        prepare = reverse("coin_bakery_prepare", args=[order.pk])
        detail = reverse("coin_bakery_order", args=[order.pk])

        other = get_user_model().objects.create_user(
            username="foreign-bakery-http"
        )

        payload = {
            "payer_address": payer,
            "recipient": recipient,
            "amount_mist": "1000000000",
        }

        self.client.force_login(other)
        self.assertEqual(self.client.post(begin, payload).status_code, 404)

        self.client.force_login(self.buyer)

        from django.test import Client

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.buyer)
        self.assertEqual(csrf_client.post(begin, payload).status_code, 403)

        self.assertContains(self.client.get(detail), 'id="bakery-pay"')

        invalid = dict(payload, amount_mist="999")
        self.assertEqual(self.client.post(begin, invalid).status_code, 400)

        intent.refresh_from_db()
        self.assertNotIn("bakery_sui_attempt", intent.metadata)

        self.assertEqual(self.client.post(begin, payload).status_code, 200)
        self.assertEqual(self.client.post(begin, payload).status_code, 400)

        page = self.client.get(detail)
        self.assertNotContains(page, 'id="bakery-pay"')
        self.assertContains(page, "Verify Existing Payment")

        with patch(
            "auctions.coin_bakery_views.prepare_vending_checkout"
        ) as service:
            self.client.post(prepare)
            service.assert_not_called()

        response = self.client.post(message, {
            "tx_digest": "A" * 44,
            "payer_address": payer,
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(str(order.pk), response.json()["message"])

        response = self.client.post(message, {
            "tx_digest": "A" * 44,
            "payer_address": recipient,
        })
        self.assertEqual(response.status_code, 400)

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
        self.assertIsNone(intent.paid_at)


    def test_p2p_cannot_reuse_legacy_sui_transaction(self):
        from datetime import timedelta
        from unittest.mock import patch
        from .p2p_payment_services import (
            P2PPaymentError, settle_p2p_sui_payment,
        )

        digest = "isolated-cross-payment-fixture"
        recipient = "0x" + "5" * 64

        PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="20.00",
            currency="USD",
            settlement_source="sui",
            settlement_reference=digest,
            paid_at=timezone.now(),
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="20.00",
            currency="USD",
            settlement_source="sui",
            metadata={
                "purchase_channel": "p2p",
                "payment_method": "sui",
                "sui_payment_address": recipient,
                "sui_required_mist": "1000000000",
                "sui_quote_expires_at": (
                    timezone.now() + timedelta(minutes=10)
                ).isoformat(),
            },
        )

        with patch(
            "auctions.p2p_payment_services.verify_sui_payment"
        ) as verifier:
            with self.assertRaises(P2PPaymentError):
                settle_p2p_sui_payment(
                    payment_intent_id=intent.pk,
                    tx_digest=digest,
                )
            verifier.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")


    def test_p2p_new_sale_has_no_free_coin(self):
        from unittest.mock import patch
        from .p2p_payment_services import _post_commit_p2p_founder_coin_draft

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="fulfilled",
            amount="20.00",
            currency="USD",
            settlement_source="sui",
            metadata={
                "purchase_channel": "p2p",
                "legacy_matching_coin_allowed": False,
                "founder_account_id": 1,
            },
        )

        with patch(
            "auctions.founder_coin_services.create_founder_coin_draft"
        ) as publish:
            self.assertEqual(
                _post_commit_p2p_founder_coin_draft(intent.pk),
                (None, False),
            )
            publish.assert_not_called()

    def test_unpaid_order_cannot_export_publication(self):
        from .coin_bakery_publication import bakery_publication_request

        order = self.order()

        with self.assertRaises(CoinBakeryError):
            bakery_publication_request(order.pk)

    def test_paid_publication_request_is_deterministic(self):
        from .coin_bakery_publication import bakery_publication_request

        order = self.order("btc")
        intent = self.settle(order)
        fulfill_payment_intent(intent.pk)

        first = bakery_publication_request(order.pk)
        second = bakery_publication_request(order.pk)

        self.assertEqual(first, second)
        self.assertEqual(first["supply_base_units"], "21000000000000")
        self.assertEqual(first["decimals"], 6)
        self.assertEqual(first["policy"], "bakery-v2")
        self.assertEqual(first["recipient_address"], order.recipient_address)
        self.assertEqual(first["icon_url"], order.image_url)

        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_PAID)
        self.assertIsNone(order.asset.coin_type)

    def test_publication_rejects_modified_artwork(self):
        from .coin_bakery_publication import bakery_publication_request

        order = self.order("btc")
        intent = self.settle(order)
        fulfill_payment_intent(intent.pk)

        with open(order.image.path, "ab") as artwork:
            artwork.write(b"modified")

        with self.assertRaises(CoinBakeryError):
            bakery_publication_request(order.pk)

    def test_paid_artifact_binding_and_immutable_retry(self):
        import base64
        import hashlib

        from .coin_bakery_publication import (
            bakery_publication_request,
            bind_bakery_publication_artifact,
        )

        order = self.order("btc")
        intent = self.settle(order)
        fulfill_payment_intent(intent.pk)

        request = bakery_publication_request(order.pk)
        source = "Synthetic source fixture"
        bytecode = b"synthetic-bytecode-fixture"

        artifact = {
            key: request[key]
            for key in (
                "publication_key", "network", "chain",
                "recipient_address", "module_name", "coin_struct_name",
            )
        }

        artifact.update({
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "artifact_sha256": hashlib.sha256(bytecode).hexdigest(),
            "modules": [base64.b64encode(bytecode).decode()],
            "dependency_ids": [
                "0x" + "0" * 63 + "1",
                "0x" + "0" * 63 + "2",
            ],
        })

        bundle = {
            "request": request,
            "artifact": artifact,
            "source": source,
            "compiler": {
                "version": "sui synthetic-fixture",
                "sha256": "f" * 64,
            },
        }

        first = bind_bakery_publication_artifact(
            order_id=order.pk, bundle=bundle,
        )

        second = bind_bakery_publication_artifact(
            order_id=order.pk, bundle=bundle,
        )

        self.assertEqual(first, second)

        order.refresh_from_db()
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_PUBLISHING)
        self.assertIsNone(order.asset.coin_type)

        artifact["recipient_address"] = "0x" + "9" * 64

        with self.assertRaises(CoinBakeryError):
            bind_bakery_publication_artifact(
                order_id=order.pk, bundle=bundle,
            )

        artifact["recipient_address"] = request["recipient_address"]
        bytecode = b"replacement-module"

        artifact["modules"] = [base64.b64encode(bytecode).decode()]
        artifact["artifact_sha256"] = hashlib.sha256(bytecode).hexdigest()

        with self.assertRaises(CoinBakeryError):
            bind_bakery_publication_artifact(
                order_id=order.pk, bundle=bundle,
            )

    @override_settings(COIN_BAKERY_PUBLICATION_ENABLED=False)
    def test_publication_execution_disabled_by_default(self):
        from unittest.mock import patch
        from .coin_bakery_publication import advance_bakery_publication

        order = self.order()

        with patch(
            "auctions.sui_adapter.accept_creator_publication"
        ) as adapter:
            with self.assertRaises(CoinBakeryError):
                advance_bakery_publication(
                    order_id=order.pk,
                    bundle={},
                    action="accept",
                )
            adapter.assert_not_called()

    @override_settings(
        COIN_BAKERY_PUBLICATION_ENABLED=True,
        COIN_BAKERY_COMPILER_SHA256="f" * 64,
    )
    def test_publication_rejects_unapproved_compiler(self):
        from unittest.mock import patch
        from .coin_bakery_publication import advance_bakery_publication

        order = self.order()

        with patch(
            "auctions.sui_adapter.accept_creator_publication"
        ) as adapter:
            with self.assertRaises(CoinBakeryError):
                advance_bakery_publication(
                    order_id=order.pk,
                    bundle={"compiler": {"sha256": "a" * 64}},
                    action="accept",
                )
            adapter.assert_not_called()

    @override_settings(
        COIN_BAKERY_PUBLICATION_ENABLED=True,
        COIN_BAKERY_COMPILER_SHA256="f" * 64,
    )
    def test_final_delivery_requires_exact_genesis_proof(self):
        import hashlib
        import base64
        from unittest.mock import patch

        from .coin_bakery_publication import (
            bakery_publication_request,
            complete_bakery_publication,
        )

        order = self.order("btc")
        intent = self.settle(order)
        fulfill_payment_intent(intent.pk)

        request = bakery_publication_request(order.pk)
        source = "fixture source"
        bytecode = b"fixture bytecode"

        artifact = {
            key: request[key] for key in (
                "publication_key", "network", "chain",
                "recipient_address", "module_name", "coin_struct_name",
            )
        }

        artifact.update({
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "artifact_sha256": hashlib.sha256(bytecode).hexdigest(),
            "modules": [base64.b64encode(bytecode).decode()],
            "dependency_ids": [
                "0x" + "0" * 63 + "1",
                "0x" + "0" * 63 + "2",
            ],
        })

        bundle = {
            "request": request,
            "artifact": artifact,
            "source": source,
            "compiler": {
                "version": "sui fixture",
                "sha256": "f" * 64,
            },
        }

        package = "0x" + "6" * 64
        digest = "A" * 44
        registration_digest = "B" * 44
        currency_id = "0x" + "7" * 64

        coin_type = (
            package + "::" + request["module_name"]
            + "::" + request["coin_struct_name"]
        )

        remote = {
            **artifact,
            "state": "confirmed",
            "package_id": package,
            "coin_type": coin_type,
            "tx_digest": digest,
            "metadata_cap_object_id": "0x" + "8" * 64,
            "registered_currency_object_id": currency_id,
            "registration_tx_digest": registration_digest,
            "registered_at": "fixture-registration",
        }

        proof = {
            "network": "mainnet",
            "genesis_tx_digest": digest,
            "recipient_address": request["recipient_address"],
            "genesis_received_base_units": "21000000000000",
            "metadata_cap_owner": request["recipient_address"],
            "name": request["name"],
            "description": request["description"],
            "icon_url": request["icon_url"],
        }

        supply = {
            "publication_key": request["publication_key"],
            "coin_type": coin_type,
            "currency_object_id": currency_id,
            "supply_state": "fixed",
            "decimals": 6,
            "symbol": request["symbol"],
            "supply_base_units": "21000000000000",
            "previous_transaction": registration_digest,
            "registered": True,
            "bakery_proof": proof,
        }

        seeded = {
            **remote,
            "coin_image_url": request["icon_url"],
            "coin_image_tx_digest": digest,
            "coin_image_change_count": 0,
        }

        with patch(
            "auctions.sui_adapter.get_creator_publication",
            return_value={"publication": remote},
        ), patch(
            "auctions.sui_adapter.get_creator_publication_supply",
        ) as supply_api, patch(
            "auctions.sui_adapter._request",
            return_value={"publication": seeded},
        ) as seed_api:

            for invalid in (
                {"genesis_received_base_units": "21000000000000000"},
                {"metadata_cap_owner": "0x" + "9" * 64},
                {"icon_url": "https://incorrect.example/image.png"},
            ):
                supply_api.return_value = {
                    "supply": {
                        **supply,
                        "bakery_proof": {**proof, **invalid},
                    }
                }

                with self.assertRaises(CoinBakeryError):
                    complete_bakery_publication(
                        order_id=order.pk, bundle=bundle,
                    )

                intent.refresh_from_db()
                self.assertEqual(intent.status, "settled")
                self.assertIsNone(intent.fulfilled_at)

            seed_api.assert_not_called()

            supply_api.return_value = {"supply": supply}

            result = complete_bakery_publication(
                order_id=order.pk, bundle=bundle,
            )
            self.assertTrue(result["changed"])

            result = complete_bakery_publication(
                order_id=order.pk, bundle=bundle,
            )
            self.assertFalse(result["changed"])
            self.assertEqual(seed_api.call_count, 1)

        intent.refresh_from_db()
        order.refresh_from_db()

        self.assertEqual(intent.status, "fulfilled")
        self.assertEqual(order.status, CoinBakeryOrder.STATUS_PUBLISHED)
        self.assertEqual(order.asset.status, EconomyAsset.STATUS_ACTIVE)
        self.assertEqual(order.asset.coin_type, coin_type)
        self.assertIsNotNone(order.asset.supply_fixed_at)


    def standalone_rebrand_fixture(self, suffix="RB"):
        options = override_settings(COIN_BAKERY_REBRAND_ENABLED=True)
        options.enable()
        self.addCleanup(options.disable)

        order = self.order("btc", suffix)
        order.status = CoinBakeryOrder.STATUS_PUBLISHED
        order.paid_at = timezone.now()
        order.published_at = timezone.now()
        order.save()

        asset = order.asset
        asset.status = EconomyAsset.STATUS_ACTIVE
        asset.coin_type = "0x" + "4" * 64 + "::fixture::FIXTURE"
        asset.supply_fixed_at = timezone.now()
        asset.save()

        order.payment_intent.status = "fulfilled"
        order.payment_intent.save()

        from .coin_rebrand_services import bakery_rebrand_order

        asset.refresh_from_db()
        self.assertEqual(
            bakery_rebrand_order(asset, self.buyer).pk,
            order.pk,
        )

        VendingProduct.objects.get_or_create(
            product_key="founder-coin-rebrand",
            defaults={
                "seller": order.payment_intent.vending_product.seller,
                "display_name": "Coin Rebrand",
                "price_usd": Decimal("5.00"),
                "fulfillment_type": "coin_rebrand",
                "is_active": True,
            },
        )

        return order, {
            "user": self.buyer,
            "asset_id": asset.pk,
            "publication_key": asset.metadata["publication_key"],
            "icon_url": "https://fanz.to/media/fixture-rebrand.png",
        }

    def test_standalone_rebrand_rejects_sui_and_credits(self):
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            create_coin_rebrand_vending_checkout,
            purchase_coin_rebrand_with_credits,
        )

        order, kwargs = self.standalone_rebrand_fixture()
        before = PaymentIntent.objects.count()

        for method in ("sui", "credits"):
            with self.assertRaisesRegex(
                CoinRebrandPaymentError,
                "currently accept BTC or DOGE",
            ):
                create_coin_rebrand_vending_checkout(
                    **kwargs, payment_method=method,
                )

        with self.assertRaises(CoinRebrandPaymentError):
            purchase_coin_rebrand_with_credits(**kwargs)

        self.assertEqual(PaymentIntent.objects.count(), before)

    def test_standalone_rebrand_rejects_changed_wallet_authority(self):
        from unittest.mock import patch
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            create_coin_rebrand_vending_checkout,
        )

        order, kwargs = self.standalone_rebrand_fixture()
        before = PaymentIntent.objects.count()

        with patch(
            "auctions.sui_adapter.get_creator_coin_image_status",
            return_value={"coin_image": {
                "metadata_cap_owner": "0x" + "9" * 64,
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            }},
        ):
            with self.assertRaisesRegex(
                CoinRebrandPaymentError,
                "branding authority requires reconciliation",
            ):
                create_coin_rebrand_vending_checkout(
                    **kwargs, payment_method="btc",
                )

        self.assertEqual(PaymentIntent.objects.count(), before)

    def test_standalone_rebrand_prevents_duplicate_invoice(self):
        from unittest.mock import patch
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            create_coin_rebrand_vending_checkout,
        )

        order, kwargs = self.standalone_rebrand_fixture()

        with patch(
            "auctions.sui_adapter.get_creator_coin_image_status",
            return_value={"coin_image": {
                "metadata_cap_owner": order.recipient_address,
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            }},
        ), patch(
            "auctions.vending_services.prepare_vending_checkout",
            side_effect=lambda payment_intent: payment_intent,
        ) as prepare:
            intent = create_coin_rebrand_vending_checkout(
                **kwargs, payment_method="btc",
            )

            self.assertEqual(intent.amount, Decimal("5.00"))

            with self.assertRaisesRegex(
                CoinRebrandPaymentError,
                "A rebrand checkout already exists",
            ):
                create_coin_rebrand_vending_checkout(
                    **kwargs, payment_method="doge",
                )

            prepare.assert_called_once()

    def test_standalone_rebrand_generic_sui_settlement_rejected(self):
        from unittest.mock import patch
        from .sui_payment_services import (
            SuiPaymentSettlementError,
            settle_sui_payment,
        )
        from .vending_services import create_vending_payment_intent

        order, kwargs = self.standalone_rebrand_fixture("SG")
        product = VendingProduct.objects.get(
            product_key="founder-coin-rebrand"
        )

        intent = create_vending_payment_intent(
            product=product,
            buyer=self.buyer,
            payment_method="sui",
            purpose="platform_service",
            metadata={
                "service": "founder_coin_rebrand",
                "asset_id": order.asset_id,
                "publication_key": kwargs["publication_key"],
                "icon_url": kwargs["icon_url"],
                "owner_root_id": self.buyer.pk,
            },
        )
        before = dict(intent.metadata)

        with patch(
            "auctions.sui_payment_services.verify_sui_payment",
            side_effect=AssertionError("Unexpected SUI verification"),
        ) as verify:
            with self.assertRaisesRegex(
                SuiPaymentSettlementError,
                "Standalone coin rebrands require BTC or DOGE",
            ):
                settle_sui_payment(
                    payment_intent_id=intent.pk,
                    tx_digest="1" * 43,
                    recipient_address=order.recipient_address,
                    minimum_amount_mist=1,
                )

            verify.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
        self.assertEqual(intent.metadata, before)
        self.assertFalse(intent.settlement_reference)

    def test_standalone_doge_rebrand_checkout_and_entitlement(self):
        from unittest.mock import patch
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            create_coin_rebrand_vending_checkout,
            get_paid_coin_rebrand_entitlement,
            recoverable_coin_rebrand_payments,
        )

        order, kwargs = self.standalone_rebrand_fixture("DR")

        def fake_invoice(payment_intent):
            payment_intent.btcpay_invoice_id = "synthetic-doge-rebrand"
            payment_intent.btcpay_checkout_link = (
                "https://checkout.invalid/synthetic-doge-rebrand"
            )
            payment_intent.status = "invoice_created"
            payment_intent.save()
            return payment_intent

        with patch(
            "auctions.sui_adapter.get_creator_coin_image_status",
            return_value={"coin_image": {
                "metadata_cap_owner": order.recipient_address,
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            }},
        ), patch(
            "auctions.btcpay.create_payment_intent_invoice",
            side_effect=fake_invoice,
        ) as invoice:
            intent = create_coin_rebrand_vending_checkout(
                **kwargs, payment_method="doge",
            )
            invoice.assert_called_once()

        self.assertEqual(intent.amount, Decimal("5.00"))
        self.assertEqual(intent.currency, "USD")
        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_BTCPAY,
        )
        self.assertEqual(intent.metadata["payment_method"], "doge")
        self.assertEqual(intent.status, "invoice_created")

        rows = recoverable_coin_rebrand_payments(
            user=self.buyer, payment_intent_id=intent.pk,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["method"], "doge")
        self.assertEqual(
            rows[0]["invoice_url"], intent.btcpay_checkout_link,
        )

        # Synthetic settlement fixture only. No provider call.
        intent.status = "settled"
        intent.save(update_fields=["status"])

        fulfilled, changed = fulfill_payment_intent(intent.pk)
        self.assertTrue(changed)
        self.assertEqual(fulfilled.status, "fulfilled")

        paid, asset, key, icon = get_paid_coin_rebrand_entitlement(
            user=self.buyer, payment_intent_id=intent.pk,
        )
        self.assertEqual(paid.pk, intent.pk)
        self.assertEqual(asset.pk, order.asset_id)
        self.assertEqual(key, kwargs["publication_key"])
        self.assertEqual(icon, kwargs["icon_url"])

        stranger = get_user_model().objects.create_user(
            username="unrelated-rebrand-buyer",
        )
        self.assertEqual(
            recoverable_coin_rebrand_payments(
                user=stranger, payment_intent_id=intent.pk,
            ),
            [],
        )
        with self.assertRaises(CoinRebrandPaymentError):
            get_paid_coin_rebrand_entitlement(
                user=stranger, payment_intent_id=intent.pk,
            )


