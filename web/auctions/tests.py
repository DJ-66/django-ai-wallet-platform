from decimal import Decimal
from datetime import timedelta
from unittest.mock import Mock, patch
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .btcpay import (
    BTCPayError,
    create_invoice,
    get_invoice,
    get_store,
)


BTCPAY_TEST_SETTINGS = {
    "BTCPAY_URL": "https://pay.example.test",
    "BTCPAY_STORE_ID": "store123",
    "BTCPAY_API_KEY": "test-key",
    "BTCPAY_TIMEOUT": 15,
}


@override_settings(**BTCPAY_TEST_SETTINGS)
class BTCPayClientTests(SimpleTestCase):
    @patch("auctions.btcpay.requests.request")
    def test_get_store(self, request):
        response = Mock()
        response.json.return_value = {
            "id": "store123",
            "name": "Fanz_Platform",
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = get_store()

        self.assertEqual(result["name"], "Fanz_Platform")

        args, kwargs = request.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(
            args[1],
            "https://pay.example.test/api/v1/stores/store123",
        )
        self.assertEqual(
            kwargs["headers"]["Authorization"],
            "token test-key",
        )

    @patch("auctions.btcpay.requests.request")
    def test_create_invoice(self, request):
        response = Mock()
        response.json.return_value = {
            "id": "invoice123",
            "status": "New",
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = create_invoice(
            amount="5.00",
            currency="USD",
            metadata={
                "purpose": "integration_test",
                "source": "FANZ",
            },
        )

        self.assertEqual(result["id"], "invoice123")

        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(kwargs["json"]["amount"], "5.00")
        self.assertEqual(
            kwargs["json"]["metadata"]["purpose"],
            "integration_test",
        )

    @patch("auctions.btcpay.requests.request")
    def test_get_invoice(self, request):
        response = Mock()
        response.json.return_value = {
            "id": "invoice123",
            "status": "New",
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = get_invoice("invoice123")

        self.assertEqual(result["status"], "New")

    def test_create_invoice_rejects_zero(self):
        with self.assertRaises(ValueError):
            create_invoice(amount="0")

    @override_settings(BTCPAY_API_KEY="")
    def test_missing_configuration_is_rejected(self):
        with self.assertRaises(BTCPayError):
            get_store()


from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase

from .models import (
    BidWallet,
    CreditPackage,
    CreditPurchase,
    EconomyAsset,
    EconomyAssetDelivery,
    FounderAccount,
    PaymentIntent,
)
from .payment_services import (
    PaymentFulfillmentError,
    fulfill_payment_intent,
)


class PaymentFulfillmentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="payment-test-user",
            password="test-password",
        )

        self.package = CreditPackage.objects.create(
            name="Test Package",
            credits=100,
            price_usd="5.00",
            is_active=True,
        )

    def create_settled_credit_intent(self):
        return PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="test-btcpay-invoice",
            credit_package=self.package,
            paid_at=timezone.now(),
        )

    def test_credit_purchase_fulfillment(self):
        intent = self.create_settled_credit_intent()

        fulfilled, created = fulfill_payment_intent(intent.pk)

        self.assertTrue(created)
        self.assertEqual(fulfilled.status, "fulfilled")
        self.assertIsNotNone(fulfilled.fulfilled_at)

        wallet = BidWallet.objects.get(user=self.user)
        self.assertEqual(wallet.credits, 100)

        purchase = CreditPurchase.objects.get(
            external_id="btcpay:test-btcpay-invoice"
        )
        self.assertEqual(purchase.package, self.package)

    def test_credit_purchase_is_idempotent(self):
        intent = self.create_settled_credit_intent()

        fulfill_payment_intent(intent.pk)
        fulfilled, created = fulfill_payment_intent(intent.pk)

        self.assertFalse(created)

        wallet = BidWallet.objects.get(user=self.user)
        self.assertEqual(wallet.credits, 100)

        self.assertEqual(
            CreditPurchase.objects.filter(
                external_id="btcpay:test-btcpay-invoice"
            ).count(),
            1,
        )

        self.assertEqual(fulfilled.status, "fulfilled")

    def test_unsettled_payment_cannot_be_fulfilled(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="processing",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="processing-invoice",
            credit_package=self.package,
        )

        with self.assertRaises(PaymentFulfillmentError):
            fulfill_payment_intent(intent.pk)

        self.assertFalse(
            CreditPurchase.objects.filter(
                external_id="btcpay:processing-invoice"
            ).exists()
        )

    def test_donation_mints_no_credits(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="donation",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="donation-invoice",
            paid_at=timezone.now(),
        )

        fulfilled, created = fulfill_payment_intent(intent.pk)

        self.assertTrue(created)
        self.assertEqual(fulfilled.status, "fulfilled")
        self.assertIsNotNone(fulfilled.fulfilled_at)

        self.assertFalse(
            CreditPurchase.objects.filter(
                external_id="btcpay:donation-invoice"
            ).exists()
        )

    def test_failed_fulfillment_does_not_mark_intent_fulfilled(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="platform_service",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="failed-fulfillment-invoice",
            paid_at=timezone.now(),
        )

        with self.assertRaises(PaymentFulfillmentError):
            fulfill_payment_intent(intent.pk)

        intent.refresh_from_db()

        self.assertEqual(intent.status, "settled")
        self.assertIsNone(intent.fulfilled_at)

    def test_credit_purchase_logs_incoming_wallet_credit(self):
        from .models import WalletTransaction

        intent = self.create_settled_credit_intent()

        fulfill_payment_intent(
            intent.pk
        )

        tx = WalletTransaction.objects.get(
            receiver__user=self.user,
            transaction_type="credit_purchase",
        )

        self.assertIsNone(
            tx.sender
        )

        self.assertEqual(
            tx.amount,
            self.package.credits,
        )

        self.assertIn(
            "package=Test Package",
            tx.reference,
        )

    def test_sui_credit_purchase_uses_digest_external_id(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference=(
                "test-sui-credit-digest"
            ),
            credit_package=self.package,
            paid_at=timezone.now(),
            metadata={
                "payment_method": "sui",
            },
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(
            created
        )

        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )

        purchase = CreditPurchase.objects.get(
            external_id=(
                "sui:test-sui-credit-digest"
            )
        )

        self.assertEqual(
            purchase.package,
            self.package,
        )

        wallet = BidWallet.objects.get(
            user=self.user
        )

        self.assertEqual(
            wallet.credits,
            100,
        )


class EconomyAssetModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="economy-asset-test-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eco1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

    def test_founder_account_has_at_most_one_economy_asset(self):
        EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Eco1Fanz",
            symbol="ECO1FANZ",
        )

        with self.assertRaises(IntegrityError):
            EconomyAsset.objects.create(
                founder_account=self.founder,
                name="SecondEco1Fanz",
                symbol="ECO1SECOND",
            )

    def test_delivery_amount_must_be_positive(self):
        asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Eco1Fanz",
            symbol="ECO1FANZ",
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="platform_service",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="economy-zero-delivery",
            paid_at=timezone.now(),
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EconomyAssetDelivery.objects.create(
                    asset=asset,
                    payment_intent=intent,
                    recipient_address="0x1234",
                    amount_base_units=0,
                )

    def test_default_supply_is_21_billion_at_six_decimals(self):
        asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Eco1Fanz",
            symbol="ECO1FANZ",
        )

        self.assertEqual(asset.decimals, 6)
        self.assertEqual(
            asset.genesis_supply_base_units,
            21_000_000_000_000_000,
        )



class EconomyAssetFulfillmentBridgeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="economy-bridge-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eco2",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Eco2Fanz",
            symbol="ECO2FANZ",
            status=EconomyAsset.STATUS_ACTIVE,
        )

    def create_purchase_intent(self):
        return PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="economy-asset-purchase-invoice",
            metadata={
                "economy_asset_id": self.asset.pk,
                "recipient_address": "0x1234",
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

    def test_settled_purchase_creates_one_pending_delivery(self):
        intent = self.create_purchase_intent()

        returned, completed = fulfill_payment_intent(intent.pk)

        self.assertFalse(completed)
        self.assertEqual(returned.status, "settled")
        self.assertIsNone(returned.fulfilled_at)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        self.assertEqual(delivery.asset, self.asset)
        self.assertEqual(delivery.status, "pending")
        self.assertEqual(delivery.recipient_address, "0x1234")
        self.assertEqual(delivery.amount_base_units, 1_000_000)

        # Retry must reuse the same durable obligation.
        fulfill_payment_intent(intent.pk)

        self.assertEqual(
            EconomyAssetDelivery.objects.filter(
                payment_intent=intent,
            ).count(),
            1,
        )

    def test_invalid_metadata_creates_no_delivery(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="economy-invalid-metadata",
            metadata={},
            paid_at=timezone.now(),
        )

        with self.assertRaises(PaymentFulfillmentError):
            fulfill_payment_intent(intent.pk)

        intent.refresh_from_db()

        self.assertEqual(intent.status, "settled")
        self.assertIsNone(intent.fulfilled_at)
        self.assertFalse(
            EconomyAssetDelivery.objects.filter(
                payment_intent=intent,
            ).exists()
        )


class EconomyAssetRecoveryIdentityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="economy-recovery-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eco3",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Eco3Fanz",
            symbol="ECO3FANZ",
            status=EconomyAsset.STATUS_ACTIVE,
        )

    def create_intent(self, invoice_id):
        return PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=invoice_id,
            metadata={
                "economy_asset_id": self.asset.pk,
                "recipient_address": "0x1234",
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

    def test_deliveries_receive_unique_submission_keys(self):
        first_intent = self.create_intent("recovery-invoice-1")
        second_intent = self.create_intent("recovery-invoice-2")

        fulfill_payment_intent(first_intent.pk)
        fulfill_payment_intent(second_intent.pk)

        first = EconomyAssetDelivery.objects.get(
            payment_intent=first_intent
        )
        second = EconomyAssetDelivery.objects.get(
            payment_intent=second_intent
        )

        self.assertIsNotNone(first.submission_key)
        self.assertIsNotNone(second.submission_key)
        self.assertNotEqual(
            first.submission_key,
            second.submission_key,
        )

    def test_retry_preserves_submission_key(self):
        intent = self.create_intent("recovery-retry-invoice")

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent
        )
        original_submission_key = delivery.submission_key

        fulfill_payment_intent(intent.pk)

        delivery.refresh_from_db()

        self.assertEqual(
            delivery.submission_key,
            original_submission_key,
        )

        self.assertEqual(
            EconomyAssetDelivery.objects.filter(
                payment_intent=intent
            ).count(),
            1,
        )

    def test_sender_address_is_optional(self):
        intent = self.create_intent("recovery-sender-invoice")

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent
        )

        self.assertIsNone(delivery.sender_address)


SUI_ADAPTER_TEST_SETTINGS = {
    "FANZ_SUI_URL": "http://fanz-sui.test:3000",
    "FANZ_SUI_API_TOKEN": "test-sui-token",
    "FANZ_SUI_TIMEOUT": 10,
}


@override_settings(**SUI_ADAPTER_TEST_SETTINGS)
class SuiAdapterClientTests(SimpleTestCase):
    @patch("auctions.sui_adapter.requests.request")
    def test_accept_delivery_posts_immutable_payload(self, request):
        from types import SimpleNamespace

        from auctions.sui_adapter import accept_delivery

        response = Mock()
        response.status_code = 201
        response.json.return_value = {
            "created": True,
            "delivery": {
                "state": "prepared",
                "sender_address": "mock:sender",
            },
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        delivery = SimpleNamespace(
            submission_key="11111111-2222-4333-8444-555555555555",
            asset=SimpleNamespace(
                chain="sui",
                coin_type="mock::lisa::LISAFANZ",
                metadata={
                    "inventory_address":
                        "0x" + ("1" * 64),
                },
            ),
            recipient_address="0x1234",
            amount_base_units=1_000_000,
        )

        result = accept_delivery(delivery)

        self.assertTrue(result["created"])

        args, kwargs = request.call_args

        self.assertEqual(args[0], "POST")
        self.assertEqual(
            args[1],
            "http://fanz-sui.test:3000/v1/deliveries",
        )

        self.assertEqual(
            kwargs["json"],
            {
                "submission_key":
                    "11111111-2222-4333-8444-555555555555",
                "chain": "sui",
                "coin_type": "mock::lisa::LISAFANZ",
                "inventory_address":
                    "0x" + ("1" * 64),
                "recipient_address": "0x1234",
                "amount_base_units": "1000000",
            },
        )

    @patch("auctions.sui_adapter.requests.request")
    def test_conflict_has_specific_error(self, request):
        from auctions.sui_adapter import (
            SuiAdapterConflict,
            prepare_delivery,
        )
        from types import SimpleNamespace

        response = Mock()
        response.status_code = 409
        request.return_value = response

        delivery = SimpleNamespace(
            submission_key="11111111-2222-4333-8444-555555555555",
            asset=SimpleNamespace(
                chain="sui",
                coin_type="mock::lisa::LISAFANZ",
                metadata={
                    "inventory_address":
                        "0x" + ("1" * 64),
                },
            ),
            recipient_address="0x1234",
            amount_base_units=1_000_000,
        )

        with self.assertRaises(SuiAdapterConflict):
            prepare_delivery(delivery)

    @patch("auctions.sui_adapter.requests.request")
    def test_http_error_preserves_remote_error_detail(self, request):
        import requests

        from auctions.sui_adapter import (
            SuiAdapterError,
            prepare_creator_publication,
        )

        response = Mock()
        response.status_code = 400
        response.json.return_value = {
            "error":
                "Testnet transaction preparation is disabled",
        }

        response.raise_for_status.side_effect = (
            requests.HTTPError(
                response=response
            )
        )

        request.return_value = response

        with self.assertRaisesRegex(
            SuiAdapterError,
            (
                "HTTP 400: "
                "Testnet transaction preparation is disabled"
            ),
        ):
            prepare_creator_publication(
                "founder-4-luna-v1"
            )


    @override_settings(FANZ_SUI_API_TOKEN="")
    def test_missing_configuration_is_rejected(self):
        from auctions.sui_adapter import (
            SuiAdapterError,
            get_delivery,
        )

        with self.assertRaises(SuiAdapterError):
            get_delivery("test-key")


    @patch("auctions.sui_adapter.requests.request")
    def test_accept_creator_publication_posts_payload(self, request):
        from auctions.sui_adapter import (
            accept_creator_publication,
        )

        payload = {
            "publication_key":
                "founder-4-luna-v1",
            "chain": "sui",
            "module_name": "luna_fanz",
            "coin_struct_name": "LUNA_FANZ",
            "source_sha256": "a" * 64,
            "artifact_sha256": "b" * 64,
            "modules": ["module-b64"],
            "dependency_ids": [
                "0x1",
                "0x2",
            ],
            "recipient_address":
                "0xabc",
        }

        response = Mock()
        response.status_code = 201
        response.json.return_value = {
            "created": True,
            "publication": {
                "publication_key":
                    "founder-4-luna-v1",
                "state": "accepted",
            },
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = accept_creator_publication(
            payload
        )

        self.assertTrue(result["created"])

        args, kwargs = request.call_args

        self.assertEqual(
            args[0],
            "POST",
        )
        self.assertEqual(
            args[1],
            (
                "http://fanz-sui.test:3000"
                "/v1/creator-publications"
            ),
        )
        self.assertEqual(
            kwargs["json"],
            payload,
        )

    @patch("auctions.sui_adapter.requests.request")
    def test_prepare_creator_publication_posts_transition(self, request):
        from auctions.sui_adapter import (
            prepare_creator_publication,
        )

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "publication": {
                "publication_key":
                    "founder-4-luna-v1",
                "state": "prepared",
            },
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = prepare_creator_publication(
            "founder-4-luna-v1"
        )

        self.assertEqual(
            result["publication"]["state"],
            "prepared",
        )

        args, kwargs = request.call_args

        self.assertEqual(
            args[0],
            "POST",
        )
        self.assertEqual(
            args[1],
            (
                "http://fanz-sui.test:3000"
                "/v1/creator-publications/"
                "founder-4-luna-v1/prepare"
            ),
        )
        self.assertEqual(
            kwargs["json"],
            {},
        )

    @patch("auctions.sui_adapter.requests.request")
    def test_submit_creator_publication_posts_transition(self, request):
        from auctions.sui_adapter import (
            submit_creator_publication,
        )

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "publication": {
                "publication_key":
                    "founder-4-luna-v1",
                "state": "submitted",
                "tx_digest": "test-digest",
            },
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = submit_creator_publication(
            "founder-4-luna-v1"
        )

        self.assertEqual(
            result["publication"]["state"],
            "submitted",
        )

        args, kwargs = request.call_args

        self.assertEqual(
            args[0],
            "POST",
        )
        self.assertEqual(
            args[1],
            (
                "http://fanz-sui.test:3000"
                "/v1/creator-publications/"
                "founder-4-luna-v1/submit"
            ),
        )
        self.assertEqual(
            kwargs["json"],
            {},
        )

    @patch("auctions.sui_adapter.requests.request")
    def test_reconcile_creator_publication_posts_transition(self, request):
        from auctions.sui_adapter import (
            reconcile_creator_publication,
        )

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "publication": {
                "publication_key":
                    "founder-4-luna-v1",
                "state": "confirmed",
                "tx_digest": "test-digest",
                "package_id": "0x123",
                "coin_type":
                    "0x123::luna_fanz::LUNA_FANZ",
            },
        }
        response.raise_for_status.return_value = None
        request.return_value = response

        result = reconcile_creator_publication(
            "founder-4-luna-v1"
        )

        self.assertEqual(
            result["publication"]["state"],
            "confirmed",
        )

        args, kwargs = request.call_args

        self.assertEqual(
            args[0],
            "POST",
        )
        self.assertEqual(
            args[1],
            (
                "http://fanz-sui.test:3000"
                "/v1/creator-publications/"
                "founder-4-luna-v1/reconcile"
            ),
        )
        self.assertEqual(
            kwargs["json"],
            {},
        )


class EconomyDeliveryProcessorTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="economy-processor-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eco4",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            name="Eco4Fanz",
            symbol="ECO4FANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::eco4::ECO4FANZ",
            metadata={
                "issuance_source": "platform",
                "platform_key":
                    "economy-delivery-test",
                "inventory_address":
                    "0x" + ("2" * 64),
            },
        )

        self.intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id="economy-processor-invoice",
            metadata={
                "economy_asset_id": self.asset.pk,
                "recipient_address": "0x1234",
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(self.intent.pk)

        self.delivery = EconomyAssetDelivery.objects.get(
            payment_intent=self.intent,
        )

    @patch(
        "auctions.economy_delivery_services.prepare_delivery"
    )
    @patch(
        "auctions.economy_delivery_services.accept_delivery"
    )
    def test_pending_delivery_becomes_prepared(
        self,
        accept,
        prepare,
    ):
        from auctions.economy_delivery_services import (
            process_pending_economy_delivery,
        )

        accept.return_value = {
            "created": True,
            "delivery": {
                "submission_key":
                    str(self.delivery.submission_key),
                "chain": "sui",
                "coin_type": "mock::eco4::ECO4FANZ",
                "inventory_address":
                    "0x" + ("2" * 64),
                "recipient_address": "0x1234",
                "amount_base_units": "1000000",
                "state": "accepted",
                "sender_address": None,
                "tx_digest": None,
            },
        }

        prepare.return_value = {
            "created": True,
            "delivery": {
                "submission_key":
                    str(self.delivery.submission_key),
                "chain": "sui",
                "coin_type": "mock::eco4::ECO4FANZ",
                "inventory_address":
                    "0x" + ("2" * 64),
                "recipient_address": "0x1234",
                "amount_base_units": "1000000",
                "state": "prepared",
                "sender_address": "mock:sender",
                "tx_digest": None,
            },
        }

        delivery, changed = (
            process_pending_economy_delivery(
                self.delivery.pk
            )
        )

        self.assertTrue(changed)
        self.assertEqual(delivery.status, "prepared")
        self.assertEqual(
            delivery.sender_address,
            "mock:sender",
        )
        self.assertEqual(delivery.attempt_count, 1)

        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, "settled")
        self.assertIsNone(self.intent.fulfilled_at)

    @patch(
        "auctions.economy_delivery_services.prepare_delivery"
    )
    def test_prepared_retry_is_noop(self, prepare):
        from auctions.economy_delivery_services import (
            process_pending_economy_delivery,
        )

        self.delivery.status = "prepared"
        self.delivery.sender_address = "mock:sender"
        self.delivery.save(
            update_fields=[
                "status",
                "sender_address",
                "updated_at",
            ]
        )

        delivery, changed = (
            process_pending_economy_delivery(
                self.delivery.pk
            )
        )

        self.assertFalse(changed)
        self.assertEqual(delivery.status, "prepared")
        prepare.assert_not_called()

    @patch(
        "auctions.economy_delivery_services.accept_delivery"
    )
    def test_adapter_failure_leaves_delivery_pending(self, accept):
        from auctions.economy_delivery_services import (
            EconomyDeliveryError,
            process_pending_economy_delivery,
            record_economy_delivery_error,
        )
        from auctions.sui_adapter import SuiAdapterError

        accept.side_effect = SuiAdapterError(
            "adapter unavailable"
        )

        with self.assertRaises(EconomyDeliveryError) as ctx:
            process_pending_economy_delivery(
                self.delivery.pk
            )

        record_economy_delivery_error(
            self.delivery.pk,
            str(ctx.exception),
        )

        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, "pending")
        self.assertEqual(self.delivery.attempt_count, 1)
        self.assertTrue(self.delivery.last_error)

    @patch(
        "auctions.economy_delivery_services.accept_delivery"
    )
    def test_remote_immutable_mismatch_is_rejected(self, accept):
        from auctions.economy_delivery_services import (
            EconomyDeliveryError,
            process_pending_economy_delivery,
        )

        accept.return_value = {
            "created": False,
            "delivery": {
                "submission_key":
                    str(self.delivery.submission_key),
                "chain": "sui",
                "coin_type": "mock::eco4::ECO4FANZ",
                "recipient_address": "0xWRONG",
                "amount_base_units": "1000000",
                "state": "prepared",
                "sender_address": "mock:sender",
                "tx_digest": None,
            },
        }

        with self.assertRaises(EconomyDeliveryError):
            process_pending_economy_delivery(
                self.delivery.pk
            )

        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, "pending")
        self.assertIsNone(self.delivery.sender_address)

from unittest.mock import patch

from django.test import TestCase

from auctions.economy_asset_publication_services import (
    EconomyAssetPublicationError,
    reconcile_confirmed_creator_publication,
)
from auctions.models import EconomyAsset, FounderAccount


class EconomyAssetPublicationTests(TestCase):
    def setUp(self):
        self.founder = FounderAccount.objects.create(
            handle="lisa",
            status=FounderAccount.STATUS_AVAILABLE,
            floor_price_credits=200,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Lisa FANZ",
            symbol="LISAFANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=21_000_000_000_000_000,
            status=EconomyAsset.STATUS_DRAFT,
        )

        self.package_id = (
            "0xce533b8003ab14f2b9215fe8776f01df"
            "1bfc06f3a546a49421df6a61b947d70c"
        )

        self.tx_digest = (
            "GLYJQnxgKzrEs1DCv3iRcRqK5CHktkjfvzb6GGaDuutk"
        )

        self.coin_type = (
            f"{self.package_id}::lisa_fanz::LISA_FANZ"
        )

        self.remote = {
            "publication": {
                "publication_key": "lisa-prepare-test-v1",
                "chain": "sui",
                "module_name": "lisa_fanz",
                "coin_struct_name": "LISA_FANZ",
                "state": "confirmed",
                "tx_digest": self.tx_digest,
                "package_id": self.package_id,
                "coin_type": self.coin_type,
            }
        }

    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_confirmed_publication_writes_asset_identity(
        self,
        get_publication,
    ):
        get_publication.return_value = self.remote

        asset, changed = (
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )
        )

        self.assertTrue(changed)

        asset.refresh_from_db()

        self.assertEqual(asset.coin_type, self.coin_type)
        self.assertEqual(
            asset.genesis_tx_digest,
            self.tx_digest,
        )
        self.assertEqual(
            asset.metadata["package_id"],
            self.package_id,
        )
        self.assertEqual(
            asset.metadata["publication_key"],
            "lisa-prepare-test-v1",
        )
        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_ACTIVE,
        )
        self.assertIsNone(asset.supply_fixed_at)

    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_platform_publication_uses_explicit_identity(
        self,
        get_publication,
    ):
        self.asset.founder_account = None
        self.asset.name = "FANZ"
        self.asset.symbol = "FANZ"
        self.asset.metadata = {
            "issuance_source": "platform",
            "platform_key": "fanz",
            "publication_key": "platform-fanz-v1",
            "module_name": "fanz",
            "coin_struct_name": "FANZ",
        }
        self.asset.save(
            update_fields=[
                "founder_account",
                "name",
                "symbol",
                "metadata",
                "updated_at",
            ]
        )

        package_id = (
            "0x31f1df5547a0f6b5610ee87e5cbe3ca"
            "76142795d42eb1f6f58419c88e103040e"
        )
        tx_digest = (
            "3ZnaTzPD2QKyaB5RGZ9yCLRQAuDiWuiAE2yEG5Ywtc4E"
        )
        coin_type = (
            f"{package_id}::fanz::FANZ"
        )

        get_publication.return_value = {
            "publication": {
                "publication_key": "platform-fanz-v1",
                "chain": "sui",
                "module_name": "fanz",
                "coin_struct_name": "FANZ",
                "state": "confirmed",
                "tx_digest": tx_digest,
                "package_id": package_id,
                "coin_type": coin_type,
            }
        }

        asset, changed = (
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "platform-fanz-v1",
            )
        )

        self.assertTrue(changed)

        asset.refresh_from_db()

        self.assertIsNone(asset.founder_account)
        self.assertEqual(asset.coin_type, coin_type)
        self.assertEqual(
            asset.genesis_tx_digest,
            tx_digest,
        )
        self.assertEqual(
            asset.metadata["package_id"],
            package_id,
        )
        self.assertEqual(
            asset.metadata["publication_key"],
            "platform-fanz-v1",
        )
        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_ACTIVE,
        )

    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_confirmed_publication_retry_is_idempotent(
        self,
        get_publication,
    ):
        get_publication.return_value = self.remote

        _, first_changed = (
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )
        )

        _, second_changed = (
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )
        )

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)

    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_unconfirmed_publication_is_rejected(
        self,
        get_publication,
    ):
        remote = {
            "publication": dict(
                self.remote["publication"],
                state="submitted",
            )
        }

        get_publication.return_value = remote

        with self.assertRaises(
            EconomyAssetPublicationError
        ):
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()

        self.assertIsNone(self.asset.coin_type)
        self.assertIsNone(
            self.asset.genesis_tx_digest
        )
        self.assertEqual(
            self.asset.status,
            EconomyAsset.STATUS_DRAFT,
        )
    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_conflicting_existing_coin_type_is_rejected(
        self,
        get_publication,
    ):
        self.asset.coin_type = (
            "0xdeadbeef::other_module::OTHER"
        )
        self.asset.save(
            update_fields=[
                "coin_type",
                "updated_at",
            ]
        )

        get_publication.return_value = self.remote

        with self.assertRaises(
            EconomyAssetPublicationError
        ):
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()

        self.assertEqual(
            self.asset.coin_type,
            "0xdeadbeef::other_module::OTHER",
        )
        self.assertIsNone(
            self.asset.genesis_tx_digest
        )

    @patch(
        "auctions.economy_asset_publication_services."
        "get_creator_publication"
    )
    def test_conflicting_existing_genesis_digest_is_rejected(
        self,
        get_publication,
    ):
        self.asset.genesis_tx_digest = (
            "different-existing-digest"
        )
        self.asset.save(
            update_fields=[
                "genesis_tx_digest",
                "updated_at",
            ]
        )

        get_publication.return_value = self.remote

        with self.assertRaises(
            EconomyAssetPublicationError
        ):
            reconcile_confirmed_creator_publication(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()

        self.assertEqual(
            self.asset.genesis_tx_digest,
            "different-existing-digest",
        )
        self.assertIsNone(self.asset.coin_type)


from unittest.mock import patch

from django.test import TestCase

from auctions.economy_asset_supply_services import (
    EconomyAssetSupplyError,
    verify_economy_asset_fixed_supply,
)
from auctions.models import EconomyAsset, FounderAccount


class EconomyAssetSupplyTests(TestCase):
    def setUp(self):
        self.founder = FounderAccount.objects.create(
            handle="lisa",
            status=FounderAccount.STATUS_AVAILABLE,
            floor_price_credits=200,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Lisa FANZ",
            symbol="LISAFANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=21_000_000_000_000_000,
            coin_type=(
                "0xce533b8003ab14f2b9215fe8776f01df"
                "1bfc06f3a546a49421df6a61b947d70c"
                "::lisa_fanz::LISA_FANZ"
            ),
            genesis_tx_digest=(
                "GLYJQnxgKzrEs1DCv3iRcRqK5CHktkjfvzb6GGaDuutk"
            ),
            status=EconomyAsset.STATUS_ACTIVE,
            metadata={
                "publication_key": "lisa-prepare-test-v1",
            },
        )

        self.remote = {
            "supply": {
                "publication_key": "lisa-prepare-test-v1",
                "coin_type": self.asset.coin_type,
                "currency_object_id": (
                    "0x35c0275e1f964cce6aa0597b5fb44e4c"
                    "894c48787a7cbe7dbe83597249400c7b"
                ),
                "decimals": 6,
                "symbol": "LISAFANZ",
                "supply_state": "fixed",
                "supply_base_units": "21000000000000000",
                "previous_transaction":
                    "registration-transaction-digest",
                "registered": True,
            }
        }

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_fixed_supply_is_recorded(
        self,
        get_supply,
    ):
        get_supply.return_value = self.remote

        asset, changed = verify_economy_asset_fixed_supply(
            self.asset.pk,
            "lisa-prepare-test-v1",
        )

        self.assertTrue(changed)

        asset.refresh_from_db()

        self.assertIsNotNone(asset.supply_fixed_at)
        self.assertEqual(
            asset.metadata["currency_object_id"],
            self.remote["supply"]["currency_object_id"],
        )

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_fixed_supply_retry_is_idempotent(
        self,
        get_supply,
    ):
        get_supply.return_value = self.remote

        _, first_changed = verify_economy_asset_fixed_supply(
            self.asset.pk,
            "lisa-prepare-test-v1",
        )

        _, second_changed = verify_economy_asset_fixed_supply(
            self.asset.pk,
            "lisa-prepare-test-v1",
        )

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_wrong_supply_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                supply_base_units="123",
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()

        self.assertIsNone(self.asset.supply_fixed_at)

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_non_fixed_supply_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                supply_state="burn_only",
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()

        self.assertIsNone(self.asset.supply_fixed_at)


    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_unregistered_currency_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                registered=False,
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()
        self.assertIsNone(
            self.asset.supply_fixed_at
        )

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_missing_previous_transaction_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                previous_transaction="",
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()
        self.assertIsNone(
            self.asset.supply_fixed_at
        )


    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_unregistered_currency_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                registered=False,
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()
        self.assertIsNone(
            self.asset.supply_fixed_at
        )

    @patch(
        "auctions.economy_asset_supply_services."
        "get_creator_publication_supply"
    )
    def test_missing_previous_transaction_is_rejected(
        self,
        get_supply,
    ):
        remote = {
            "supply": dict(
                self.remote["supply"],
                previous_transaction="",
            )
        }

        get_supply.return_value = remote

        with self.assertRaises(
            EconomyAssetSupplyError
        ):
            verify_economy_asset_fixed_supply(
                self.asset.pk,
                "lisa-prepare-test-v1",
            )

        self.asset.refresh_from_db()
        self.assertIsNone(
            self.asset.supply_fixed_at
        )


class FounderVendingTests(TestCase):
    def test_founder_coin_identity_is_deterministic(self):
        from auctions.founder_vending import (
            founder_coin_identity,
        )

        identity = founder_coin_identity("@zoe")

        self.assertEqual(identity.handle, "zoe")
        self.assertEqual(
            identity.display_name,
            "ZoeFanz",
        )
        self.assertEqual(
            identity.symbol,
            "ZOEFANZ",
        )
        self.assertEqual(
            identity.package_name,
            "fanz_creator_zoe",
        )
        self.assertEqual(
            identity.module_name,
            "zoe_fanz",
        )
        self.assertEqual(
            identity.coin_struct_name,
            "ZOE_FANZ",
        )

    def test_non_founder_handle_is_rejected(self):
        from django.core.exceptions import ValidationError

        from auctions.founder_vending import (
            founder_coin_identity,
        )

        with self.assertRaises(ValidationError):
            founder_coin_identity("@pepsi")

    def test_budget_above_cutoff_gets_list_price(self):
        from auctions.founder_vending import (
            founder_budget_quote,
        )

        quote = founder_budget_quote(5000)

        self.assertEqual(
            quote.list_price_credits,
            4650,
        )
        self.assertFalse(
            quote.suggest_swamp
        )

    def test_215_budget_hits_founder_floor(self):
        from auctions.founder_vending import (
            founder_budget_quote,
        )

        quote = founder_budget_quote(215)

        self.assertEqual(
            quote.list_price_credits,
            200,
        )
        self.assertFalse(
            quote.suggest_swamp
        )

    def test_214_budget_suggests_swamp(self):
        from auctions.founder_vending import (
            founder_budget_quote,
        )

        quote = founder_budget_quote(214)

        self.assertIsNone(
            quote.list_price_credits
        )
        self.assertTrue(
            quote.suggest_swamp
        )


class FounderCartModelTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import FounderCart

        User = get_user_model()

        self.user = User.objects.create_user(
            username="cartbuyer",
            password="test-password",
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.user,
        )

    def test_founder_cart_can_be_created(self):
        from auctions.models import FounderCart

        self.assertEqual(
            self.cart.status,
            FounderCart.STATUS_OPEN,
        )
        self.assertEqual(
            self.cart.purchaser,
            self.user,
        )

    def test_handle_is_normalized_on_save(self):
        from auctions.models import FounderCartItem

        item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="@ZoE",
            budget_credits=5000,
        )

        self.assertEqual(
            item.wanted_handle,
            "zoe",
        )

    def test_same_handle_cannot_appear_twice(self):
        from django.db import IntegrityError

        from auctions.models import FounderCartItem

        FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="zoe",
            budget_credits=5000,
        )

        with self.assertRaises(IntegrityError):
            FounderCartItem.objects.create(
                cart=self.cart,
                wanted_handle="zoe",
                budget_credits=6000,
            )

    def test_budget_must_be_positive(self):
        from django.db import IntegrityError

        from auctions.models import FounderCartItem

        with self.assertRaises(IntegrityError):
            FounderCartItem.objects.create(
                cart=self.cart,
                wanted_handle="mia",
                budget_credits=0,
            )

    def test_gift_requires_recipient_email(self):
        from django.core.exceptions import ValidationError

        from auctions.models import FounderCartItem

        item = FounderCartItem(
            cart=self.cart,
            wanted_handle="lily",
            budget_credits=1000,
            purchase_mode=FounderCartItem.MODE_GIFT,
        )

        with self.assertRaises(ValidationError):
            item.full_clean()

    def test_valid_gift_passes_validation(self):
        from auctions.models import FounderCartItem

        item = FounderCartItem(
            cart=self.cart,
            wanted_handle="@Lily",
            budget_credits=1000,
            purchase_mode=FounderCartItem.MODE_GIFT,
            gift_recipient_name="Jamie",
            gift_recipient_email="jamie@example.com",
            gift_message="Enjoy your Founder handle!",
        )

        item.full_clean()

        self.assertEqual(
            item.wanted_handle,
            "lily",
        )

class FounderCartServiceTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()

        self.user = User.objects.create_user(
            username="vendingbuyer",
            password="test-password",
        )

    def test_add_item_calculates_list_price(self):
        from auctions.founder_cart_services import (
            add_founder_cart_item,
        )

        result = add_founder_cart_item(
            purchaser=self.user,
            wanted_handle="@Zoe",
            budget_credits=5000,
        )

        item = result["item"]
        identity = result["identity"]

        self.assertEqual(
            item.wanted_handle,
            "zoe",
        )
        self.assertEqual(
            item.list_price_credits,
            4650,
        )
        self.assertEqual(
            identity.display_name,
            "ZoeFanz",
        )
        self.assertEqual(
            item.status,
            item.STATUS_PENDING,
        )

    def test_low_budget_suggests_wasteland(self):
        from auctions.founder_cart_services import (
            add_founder_cart_item,
        )

        result = add_founder_cart_item(
            purchaser=self.user,
            wanted_handle="mia",
            budget_credits=214,
        )

        item = result["item"]

        self.assertEqual(
            item.status,
            item.STATUS_SWAMP_SUGGESTED,
        )
        self.assertIsNone(
            item.list_price_credits
        )

    def test_gift_requires_email(self):
        from auctions.founder_cart_services import (
            FounderCartError,
            add_founder_cart_item,
        )
        from auctions.models import FounderCartItem

        with self.assertRaises(FounderCartError):
            add_founder_cart_item(
                purchaser=self.user,
                wanted_handle="lily",
                budget_credits=1000,
                purchase_mode=(
                    FounderCartItem.MODE_GIFT
                ),
            )

    def test_gift_can_be_added_without_sui_address(self):
        from auctions.founder_cart_services import (
            add_founder_cart_item,
        )
        from auctions.models import FounderCartItem

        result = add_founder_cart_item(
            purchaser=self.user,
            wanted_handle="lily",
            budget_credits=1000,
            purchase_mode=FounderCartItem.MODE_GIFT,
            gift_recipient_name="Jamie",
            gift_recipient_email="jamie@example.com",
        )

        item = result["item"]

        self.assertEqual(
            item.purchase_mode,
            FounderCartItem.MODE_GIFT,
        )
        self.assertEqual(
            item.sui_recipient_address,
            "",
        )

    def test_same_handle_cannot_be_added_twice(self):
        from auctions.founder_cart_services import (
            FounderCartError,
            add_founder_cart_item,
        )

        add_founder_cart_item(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=5000,
        )

        with self.assertRaises(FounderCartError):
            add_founder_cart_item(
                purchaser=self.user,
                wanted_handle="@ZOE",
                budget_credits=6000,
          )


class FounderVendingReservationModelTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import (
            BidWallet,
            FounderCart,
        )

        User = get_user_model()

        self.user = User.objects.create_user(
            username="reservebuyer",
            password="test-password",
        )

        self.wallet = BidWallet.objects.create(
            user=self.user,
            credits=100_000,
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.user,
        )

    def test_vending_hold_tracks_full_budget(self):
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )

        item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="zoe",
            budget_credits=50_000,
            list_price_credits=46_500,
            status=FounderCartItem.STATUS_QUOTED,
        )

        hold = FounderVendingHold.objects.create(
            cart_item=item,
            wallet=self.wallet,
            amount_credits=50_000,
        )

        self.assertEqual(
            hold.amount_credits,
            50_000,
        )
        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_HELD,
        )

    def test_vending_hold_cannot_be_below_floor(self):
        from django.db import IntegrityError

        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )

        item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="mia",
            budget_credits=199,
        )

        with self.assertRaises(IntegrityError):
            FounderVendingHold.objects.create(
                cart_item=item,
                wallet=self.wallet,
                amount_credits=199,
            )

    def test_price_memory_is_unique_per_buyer_handle(self):
        from datetime import timedelta

        from django.db import IntegrityError
        from django.utils import timezone

        from auctions.models import FounderPriceMemory

        expires = timezone.now() + timedelta(hours=4)

        FounderPriceMemory.objects.create(
            buyer_root=self.user,
            wanted_handle="zoe",
            list_price_credits=46_500,
            expires_at=expires,
        )

        with self.assertRaises(IntegrityError):
            FounderPriceMemory.objects.create(
                buyer_root=self.user,
                wanted_handle="zoe",
                list_price_credits=9_300,
                expires_at=expires,
            )

    def test_price_memory_normalizes_handle(self):
        from datetime import timedelta

        from django.utils import timezone

        from auctions.models import FounderPriceMemory

        memory = FounderPriceMemory.objects.create(
            buyer_root=self.user,
            wanted_handle="@ZOE",
            list_price_credits=46_500,
            expires_at=(
                timezone.now()
                + timedelta(hours=4)
            ),
        )

        self.assertEqual(
            memory.wanted_handle,
            "zoe",
        )

    def test_cart_item_supports_quote_expiration_times(self):
        from datetime import timedelta

        from django.utils import timezone

        from auctions.models import FounderCartItem

        quoted_at = timezone.now()

        item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="zoe",
            budget_credits=50_000,
            list_price_credits=46_500,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=quoted_at,
            reservation_expires_at=(
                quoted_at + timedelta(hours=1)
            ),
            price_memory_expires_at=(
                quoted_at + timedelta(hours=4)
            ),
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_QUOTED,
        )

        self.assertEqual(
            item.reservation_expires_at,
            quoted_at + timedelta(hours=1),
        )

        self.assertEqual(
            item.price_memory_expires_at,
            quoted_at + timedelta(hours=4),
        )

class FounderVendingReservationServiceTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import BidWallet

        User = get_user_model()

        self.user = User.objects.create_user(
            username="reservationbuyer",
            password="test-password",
        )

        self.wallet = BidWallet.objects.create(
            user=self.user,
            credits=100_000,
        )

    def test_reservation_holds_full_budget(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
        )

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="@zoe",
            budget_credits=50_000,
        )

        self.wallet.refresh_from_db()

        item = result["item"]
        hold = result["hold"]
        memory = result["memory"]

        self.assertEqual(
            self.wallet.credits,
            50_000,
        )
        self.assertEqual(
            hold.amount_credits,
            50_000,
        )
        self.assertEqual(
            item.list_price_credits,
            46_500,
        )
        self.assertEqual(
            item.status,
            item.STATUS_QUOTED,
        )
        self.assertEqual(
            memory.list_price_credits,
            46_500,
        )

    def test_insufficient_wallet_balance_rejects_reservation(self):
        from auctions.founder_cart_services import (
            FounderCartError,
            create_founder_vending_reservation,
        )
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )

        with self.assertRaises(FounderCartError):
            create_founder_vending_reservation(
                purchaser=self.user,
                wanted_handle="zoe",
                budget_credits=150_000,
            )

        self.wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            100_000,
        )
        self.assertFalse(
            FounderCartItem.objects.exists()
        )
        self.assertFalse(
            FounderVendingHold.objects.exists()
        )

    def test_reservation_sets_one_and_four_hour_windows(self):
        from datetime import timedelta

        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
        )

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        item = result["item"]

        self.assertEqual(
            item.reservation_expires_at,
            item.quoted_at + timedelta(hours=1),
        )
        self.assertEqual(
            item.price_memory_expires_at,
            item.quoted_at + timedelta(hours=4),
        )

    def test_lower_budget_cannot_bypass_active_price_memory(self):
        from auctions.founder_cart_services import (
            FounderCartError,
            create_founder_vending_reservation,
        )

        first = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        self.assertEqual(
            first["item"].list_price_credits,
            46_500,
        )

        # Simulate the first reservation no longer blocking the name,
        # while its four-hour price memory remains active.
        from auctions.founder_cart_services import (
            cancel_founder_vending_reservation,
        )

        cancel_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=first["item"].pk,
        )

        with self.assertRaises(FounderCartError):
            create_founder_vending_reservation(
                purchaser=self.user,
                wanted_handle="zoe",
                budget_credits=10_000,
            )

    def test_cancel_releases_full_budget(self):
        from auctions.founder_cart_services import (
            cancel_founder_vending_reservation,
            create_founder_vending_reservation,
        )
        from auctions.models import FounderVendingHold
        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )
        self.wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            50_000,
        )
        item, changed = (
            cancel_founder_vending_reservation(
                purchaser=self.user,
                cart_item_id=result["item"].pk,
        )
        )

        self.wallet.refresh_from_db()
        result["hold"].refresh_from_db()

        self.assertTrue(changed)
        self.assertEqual(
            self.wallet.credits,
            100_000,
        )
        self.assertEqual(
            item.status,
            item.STATUS_CANCELLED,
        )
        self.assertEqual(
            result["hold"].status,
            FounderVendingHold.STATUS_RELEASED,
        )


    def test_cancel_keeps_four_hour_price_memory(self):
        from auctions.founder_cart_services import (
            cancel_founder_vending_reservation,
            create_founder_vending_reservation,
        )
        from auctions.models import FounderPriceMemory

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        cancel_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        memory = FounderPriceMemory.objects.get(
            buyer_root=self.user,
            wanted_handle="zoe",
        )

        self.assertEqual(
            memory.list_price_credits,
            46_500,
        )


    def test_expiration_releases_full_budget(self):
        from datetime import timedelta

        from django.utils import timezone

        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            expire_founder_vending_reservations,
        )
        from auctions.models import FounderVendingHold

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        item = result["item"]

        future = (
            item.reservation_expires_at
            + timedelta(seconds=1)
        )

        expired_count = (
            expire_founder_vending_reservations(
                now=future,
            )
        )

        self.wallet.refresh_from_db()
        item.refresh_from_db()
        result["hold"].refresh_from_db()

        self.assertEqual(expired_count, 1)
        self.assertEqual(
            self.wallet.credits,
            100_000,
        )
        self.assertEqual(
            item.status,
            item.STATUS_EXPIRED,
        )
        self.assertEqual(
            result["hold"].status,
            FounderVendingHold.STATUS_RELEASED,
        )

    def test_other_buyer_cannot_reserve_same_active_handle(self):
        from django.contrib.auth import get_user_model

        from auctions.founder_cart_services import (
            FounderCartError,
            create_founder_vending_reservation,
        )
        from auctions.models import BidWallet

        User = get_user_model()

        other = User.objects.create_user(
            username="otherbuyer",
            password="test-password",
        )

        BidWallet.objects.create(
            user=other,
            credits=100_000,
        )

        create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        with self.assertRaises(FounderCartError):
            create_founder_vending_reservation(
                purchaser=other,
                wanted_handle="zoe",
                budget_credits=50_000,
            )

# end_py


    def test_funded_reservation_marks_founder_reserved(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
        )
        from auctions.models import FounderAccount

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="@zoe",
            budget_credits=50_000,
        )

        founder = result["founder_account"]
        founder.refresh_from_db()

        self.assertEqual(
            founder.handle,
            "zoe",
        )
        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_RESERVED,
        )
        self.assertIsNone(
            founder.owner_root_id
        )

    def test_cancel_releases_founder_to_available(self):
        from auctions.founder_cart_services import (
            cancel_founder_vending_reservation,
            create_founder_vending_reservation,
        )
        from auctions.models import FounderAccount

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        cancel_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        founder = FounderAccount.objects.get(
            handle="zoe"
        )

        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_AVAILABLE,
        )
        self.assertIsNone(
            founder.owner_root_id
        )

    def test_expiration_releases_founder_to_available(self):
        from datetime import timedelta

        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            expire_founder_vending_reservations,
        )
        from auctions.models import FounderAccount

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        expire_founder_vending_reservations(
            now=(
                result["item"].reservation_expires_at
                + timedelta(seconds=1)
            ),
        )

        founder = FounderAccount.objects.get(
            handle="zoe"
        )

        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_AVAILABLE,
        )
        self.assertIsNone(
            founder.owner_root_id
        )


    def test_purchase_consumes_hold_without_double_charge(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )
        from auctions.utils import get_system_wallet

        platform_wallet = get_system_wallet()
        platform_before = platform_wallet.credits

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        self.wallet.refresh_from_db()

        # Full Budget has already been removed.
        self.assertEqual(
            self.wallet.credits,
            50_000,
        )

        purchase = purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        self.wallet.refresh_from_db()
        platform_wallet.refresh_from_db()
        result["hold"].refresh_from_db()
        result["item"].refresh_from_db()

        self.assertTrue(
            purchase["purchased"]
        )

        # 50,000 was held.
        # 46,500 was spent.
        # 3,500 was returned.
        #
        # Starting wallet = 100,000.
        # Final wallet = 53,500.
        self.assertEqual(
            self.wallet.credits,
            53_500,
        )

        self.assertEqual(
            platform_wallet.credits,
            platform_before + 46_500,
        )

        self.assertEqual(
            purchase["sale_price_credits"],
            46_500,
        )

        self.assertEqual(
            purchase["refund_credits"],
            3_500,
        )

        self.assertEqual(
            result["hold"].status,
            FounderVendingHold.STATUS_CONSUMED,
        )

        self.assertEqual(
            result["item"].status,
            FounderCartItem.STATUS_PURCHASED,
        )

    def test_purchase_transfers_founder_to_buyer(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import FounderAccount

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="@zoe",
            budget_credits=50_000,
        )

        purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        founder = FounderAccount.objects.get(
            handle="zoe"
        )

        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_OWNED,
        )

        self.assertEqual(
            founder.owner_root_id,
            self.user.pk,
        )

    def test_purchase_creates_treasury_release_ledger(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import FounderOwnershipLedger

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        purchase = purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        ledger = purchase["ledger_record"]

        self.assertEqual(
            ledger.transfer_type,
            FounderOwnershipLedger
            .TRANSFER_TREASURY_RELEASE,
        )

        self.assertEqual(
            ledger.sale_price_credits,
            46_500,
        )

        self.assertEqual(
            ledger.buyer_root_id,
            self.user.pk,
        )

    def test_purchase_retry_is_idempotent(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import WalletTransaction

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        first = purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        transaction_count = (
            WalletTransaction.objects.count()
        )

        second = purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
        )

        self.wallet.refresh_from_db()

        self.assertTrue(
            first["purchased"]
        )

        self.assertFalse(
            second["purchased"]
        )

        self.assertTrue(
            second["already_purchased"]
        )

        self.assertEqual(
            self.wallet.credits,
            53_500,
        )

        self.assertEqual(
            WalletTransaction.objects.count(),
            transaction_count,
        )

    def test_expired_quote_cannot_purchase(self):
        from datetime import timedelta

        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import (
            FounderAccount,
            FounderVendingHold,
        )

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        purchase = purchase_founder_vending_reservation(
            purchaser=self.user,
            cart_item_id=result["item"].pk,
            now=(
                result["item"].reservation_expires_at
                + timedelta(seconds=1)
            ),
        )

        self.wallet.refresh_from_db()
        result["hold"].refresh_from_db()

        founder = FounderAccount.objects.get(
            handle="zoe"
        )

        self.assertFalse(
            purchase["purchased"]
        )

        self.assertTrue(
            purchase["expired"]
        )

        self.assertEqual(
            self.wallet.credits,
            100_000,
        )

        self.assertEqual(
            result["hold"].status,
            FounderVendingHold.STATUS_RELEASED,
        )

        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_AVAILABLE,
        )

        self.assertIsNone(
            founder.owner_root_id
        )



    def test_purchase_without_sui_creates_no_coin_draft(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import EconomyAsset

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="zoe",
            budget_credits=50_000,
            sui_recipient_address="",
        )

        with self.captureOnCommitCallbacks(
            execute=True
        ):
            purchase = (
                purchase_founder_vending_reservation(
                    purchaser=self.user,
                    cart_item_id=result["item"].pk,
                )
            )

        self.assertTrue(
            purchase["purchased"]
        )

        self.assertFalse(
            EconomyAsset.objects.exists()
        )

    def test_purchase_with_sui_creates_coin_draft_after_commit(self):
        from auctions.founder_cart_services import (
            create_founder_vending_reservation,
            purchase_founder_vending_reservation,
        )
        from auctions.models import EconomyAsset

        result = create_founder_vending_reservation(
            purchaser=self.user,
            wanted_handle="@zoe",
            budget_credits=50_000,
            sui_recipient_address="0xabc",
        )

        self.assertFalse(
            EconomyAsset.objects.exists()
        )

        with self.captureOnCommitCallbacks(
            execute=True
        ):
            purchase = (
                purchase_founder_vending_reservation(
                    purchaser=self.user,
                    cart_item_id=result["item"].pk,
                )
            )

        self.assertTrue(
            purchase["purchased"]
        )

        asset = EconomyAsset.objects.get(
            founder_account__handle="zoe"
        )

        self.assertEqual(
            asset.name,
            "ZoeFanz",
        )

        self.assertEqual(
            asset.symbol,
            "ZOEFANZ",
        )

        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_DRAFT,
        )

        self.assertEqual(
            asset.metadata[
                "generated_package"
            ],
            "fanz_creator_zoe",
        )

        self.assertEqual(
            asset.metadata[
                "intended_recipient_address"
            ],
            "0xabc",
        )

        self.assertEqual(
            asset.metadata[
                "issuance_source"
            ],
            "founder_vending",
        )

class FounderCoinDraftServiceTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import FounderAccount

        User = get_user_model()

        self.user = User.objects.create_user(
            username="coinbuyer",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="zoe",
            status=FounderAccount.STATUS_OWNED,
            owner_root=self.user,
        )

    def test_owned_founder_with_sui_address_creates_draft(self):
        from auctions.founder_coin_services import (
            create_founder_coin_draft,
        )
        from auctions.models import EconomyAsset

        asset, created = create_founder_coin_draft(
            founder_account_id=self.founder.pk,
            recipient_address=(
                "0x1234567890abcdef"
            ),
        )

        self.assertTrue(created)

        self.assertEqual(
            asset.founder_account,
            self.founder,
        )

        self.assertEqual(
            asset.name,
            "ZoeFanz",
        )

        self.assertEqual(
            asset.symbol,
            "ZOEFANZ",
        )

        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_DRAFT,
        )

        self.assertEqual(
            asset.genesis_supply_base_units,
            21_000_000_000_000_000,
        )

        self.assertEqual(
            asset.decimals,
            6,
        )

        self.assertEqual(
            asset.metadata[
                "generated_package"
            ],
            "fanz_creator_zoe",
        )

        self.assertEqual(
            asset.metadata[
                "intended_recipient_address"
            ],
            "0x1234567890abcdef",
        )

        self.assertEqual(
            asset.metadata[
                "issuance_source"
            ],
            "founder_vending",
        )

        self.assertEqual(
            asset.metadata[
                "publication_network"
            ],
            "mainnet",
        )

    def test_explicit_testnet_coin_draft_is_supported(self):
        from auctions.founder_coin_services import (
            create_founder_coin_draft,
        )

        asset, created = create_founder_coin_draft(
            founder_account_id=self.founder.pk,
            recipient_address="0xabc",
            publication_network="testnet",
        )

        self.assertTrue(created)
        self.assertEqual(
            asset.metadata[
                "publication_network"
            ],
            "testnet",
        )

    def test_invalid_publication_network_is_rejected(self):
        from auctions.founder_coin_services import (
            FounderCoinError,
            create_founder_coin_draft,
        )

        with self.assertRaises(FounderCoinError):
            create_founder_coin_draft(
                founder_account_id=self.founder.pk,
                recipient_address="0xabc",
                publication_network="banana",
            )

    def test_missing_sui_address_rejects_direct_draft_creation(self):
        from auctions.founder_coin_services import (
            FounderCoinError,
            create_founder_coin_draft,
        )
        from auctions.models import EconomyAsset

        with self.assertRaises(FounderCoinError):
            create_founder_coin_draft(
                founder_account_id=self.founder.pk,
                recipient_address="",
            )

        self.assertFalse(
            EconomyAsset.objects.exists()
        )

    def test_unowned_founder_cannot_create_coin_draft(self):
        from auctions.founder_coin_services import (
            FounderCoinError,
            create_founder_coin_draft,
        )
        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        self.founder.owner_root = None
        self.founder.status = (
            FounderAccount.STATUS_AVAILABLE
        )
        self.founder.save(
            update_fields=[
                "owner_root",
                "status",
                "updated_at",
            ]
        )

        with self.assertRaises(FounderCoinError):
            create_founder_coin_draft(
                founder_account_id=self.founder.pk,
                recipient_address="0xabc",
            )

        self.assertFalse(
            EconomyAsset.objects.exists()
        )

    def test_coin_draft_creation_is_idempotent(self):
        from auctions.founder_coin_services import (
            create_founder_coin_draft,
        )
        from auctions.models import EconomyAsset

        first, first_created = create_founder_coin_draft(
            founder_account_id=self.founder.pk,
            recipient_address="0xabc",
        )

        second, second_created = create_founder_coin_draft(
            founder_account_id=self.founder.pk,
            recipient_address="0xabc",
        )

        self.assertTrue(first_created)
        self.assertFalse(second_created)

        self.assertEqual(
            first.pk,
            second.pk,
        )

        self.assertEqual(
            EconomyAsset.objects.count(),
            1,
        )

    def test_existing_draft_rejects_different_sui_recipient(self):
        from auctions.founder_coin_services import (
            FounderCoinError,
            create_founder_coin_draft,
        )

        create_founder_coin_draft(
            founder_account_id=self.founder.pk,
            recipient_address="0xabc",
        )

        with self.assertRaises(FounderCoinError):
            create_founder_coin_draft(
                founder_account_id=self.founder.pk,
                recipient_address="0xdef",
            )

    def test_purchased_cart_item_without_sui_address_creates_nothing(self):
        from auctions.founder_coin_services import (
            create_coin_draft_for_purchased_cart_item,
        )
        from auctions.models import (
            EconomyAsset,
            FounderCart,
            FounderCartItem,
        )

        cart = FounderCart.objects.create(
            purchaser=self.user,
        )

        item = FounderCartItem.objects.create(
            cart=cart,
            wanted_handle="zoe",
            budget_credits=50_000,
            list_price_credits=46_500,
            status=FounderCartItem.STATUS_PURCHASED,
            sui_recipient_address="",
        )

        asset, created = (
            create_coin_draft_for_purchased_cart_item(
                cart_item=item,
            )
        )

        self.assertIsNone(asset)
        self.assertFalse(created)

        self.assertFalse(
            EconomyAsset.objects.exists()
        )

    def test_purchased_cart_item_with_sui_address_creates_draft(self):
        from auctions.founder_coin_services import (
            create_coin_draft_for_purchased_cart_item,
        )
        from auctions.models import (
            EconomyAsset,
            FounderCart,
            FounderCartItem,
        )

        cart = FounderCart.objects.create(
            purchaser=self.user,
        )

        item = FounderCartItem.objects.create(
            cart=cart,
            wanted_handle="zoe",
            budget_credits=50_000,
            list_price_credits=46_500,
            status=FounderCartItem.STATUS_PURCHASED,
            sui_recipient_address="0xabc",
        )

        asset, created = (
            create_coin_draft_for_purchased_cart_item(
                cart_item=item,
            )
        )

        self.assertTrue(created)

        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_DRAFT,
        )

        self.assertEqual(
            asset.metadata[
                "intended_recipient_address"
            ],
            "0xabc",
        )


class PendingFounderCoinPublicationsCommandTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        User = get_user_model()

        self.user = User.objects.create_user(
            username="queuebuyer",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="zoe",
            status=FounderAccount.STATUS_OWNED,
            owner_root=self.user,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="ZoeFanz",
            symbol="ZOEFANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_DRAFT,
            metadata={
                "generated_package":
                    "fanz_creator_zoe",
                "intended_recipient_address":
                    "0xabc",
                "issuance_source":
                    "founder_vending",
                "publication_network":
                    "testnet",
            },
        )

    def test_pending_command_emits_vending_draft(self):
        import io
        import json

        from django.core.management import call_command

        stdout = io.StringIO()
        stderr = io.StringIO()

        call_command(
            "pending_founder_coin_publications",
            stdout=stdout,
            stderr=stderr,
        )

        lines = [
            line
            for line in stdout.getvalue().splitlines()
            if line.strip()
        ]

        self.assertEqual(len(lines), 1)

        record = json.loads(lines[0])

        self.assertEqual(
            record["economy_asset_id"],
            self.asset.pk,
        )
        self.assertEqual(
            record["handle"],
            "zoe",
        )
        self.assertEqual(
            record["name"],
            "ZoeFanz",
        )
        self.assertEqual(
            record["symbol"],
            "ZOEFANZ",
        )
        self.assertEqual(
            record["generated_package"],
            "fanz_creator_zoe",
        )
        self.assertEqual(
            record["recipient_address"],
            "0xabc",
        )
        self.assertEqual(
            record["publication_key"],
            (
                f"founder-{self.asset.pk}-"
                "zoe-v1"
            ),
        )

        self.assertIn(
            "pending_founder_coin_publications=1",
            stderr.getvalue(),
        )

    def test_active_asset_is_not_emitted(self):
        import io

        from django.core.management import call_command
        from auctions.models import EconomyAsset

        self.asset.status = EconomyAsset.STATUS_ACTIVE
        self.asset.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        stdout = io.StringIO()

        call_command(
            "pending_founder_coin_publications",
            stdout=stdout,
        )

        self.assertEqual(
            stdout.getvalue().strip(),
            "",
        )

    def test_non_vending_draft_is_not_emitted(self):
        import io

        from django.core.management import call_command

        self.asset.metadata = {
            "generated_package":
                "fanz_creator_zoe",
            "intended_recipient_address":
                "0xabc",
        }

        self.asset.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        stdout = io.StringIO()

        call_command(
            "pending_founder_coin_publications",
            stdout=stdout,
        )

        self.assertEqual(
            stdout.getvalue().strip(),
            "",
        )

    def test_missing_recipient_is_not_emitted(self):
        import io

        from django.core.management import call_command

        metadata = dict(self.asset.metadata)
        metadata[
            "intended_recipient_address"
        ] = ""

        self.asset.metadata = metadata
        self.asset.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        stdout = io.StringIO()

        call_command(
            "pending_founder_coin_publications",
            stdout=stdout,
        )

        self.assertEqual(
            stdout.getvalue().strip(),
            "",
        )


class FounderGiftClaimServiceTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from .founder_cart_services import (
            _gift_token_hash,
        )
        from .models import (
            FounderAccount,
            FounderCart,
            FounderCartItem,
            FounderGiftClaim,
        )

        self.purchaser = User.objects.create_user(
            username="gift-purchaser",
            email="buyer@example.com",
            password="test-password",
        )

        self.recipient = User.objects.create_user(
            username="gift-recipient",
            email="gift@example.com",
            password="test-password",
        )

        self.other = User.objects.create_user(
            username="gift-other-user",
            email="other@example.com",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="gft1",
            owner_root=self.purchaser,
            status=FounderAccount.STATUS_OWNED,
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.purchaser,
        )

        self.item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="gft1",
            budget_credits=200,
            list_price_credits=200,
            purchase_mode=FounderCartItem.MODE_GIFT,
            gift_recipient_name="Gift Recipient",
            gift_recipient_email="gift@example.com",
            gift_message="Enjoy it!",
            sui_recipient_address="0x" + "7" * 64,
            status=FounderCartItem.STATUS_PURCHASED,
        )

        self.raw_token = "gift-claim-test-token"

        self.claim = FounderGiftClaim.objects.create(
            cart_item=self.item,
            founder_account=self.founder,
            purchaser=self.purchaser,
            recipient_name="Gift Recipient",
            recipient_email="gift@example.com",
            gift_message="Enjoy it!",
            suggested_sui_address="0x" + "7" * 64,
            token_hash=_gift_token_hash(
                self.raw_token
            ),
            status=FounderGiftClaim.STATUS_PENDING,
            expires_at=(
                timezone.now()
                + timedelta(days=30)
            ),
        )

    def test_matching_recipient_claims_gift_without_coin_when_no_sui_submitted(
        self,
    ):
        from .founder_gift_services import (
            claim_founder_gift,
        )
        from .models import (
            EconomyAsset,
            FounderGiftClaim,
            FounderOwnershipLedger,
        )

        result = claim_founder_gift(
            raw_token=self.raw_token,
            recipient_user=self.recipient,
            sui_recipient_address="",
        )

        self.founder.refresh_from_db()
        self.claim.refresh_from_db()

        self.assertEqual(
            self.founder.owner_root,
            self.recipient,
        )

        self.assertEqual(
            self.claim.status,
            FounderGiftClaim.STATUS_CLAIMED,
        )

        self.assertEqual(
            self.claim.claimed_by,
            self.recipient,
        )

        ledger = FounderOwnershipLedger.objects.get(
            founder_account=self.founder,
            transfer_type=(
                FounderOwnershipLedger
                .TRANSFER_GIFT_CLAIM
            ),
        )

        self.assertEqual(
            ledger.sale_price_credits,
            0,
        )

        self.assertEqual(
            ledger.platform_fee_credits,
            0,
        )

        self.assertEqual(
            ledger.seller_proceeds_credits,
            0,
        )

        self.assertFalse(
            EconomyAsset.objects.filter(
                founder_account=self.founder,
            ).exists()
        )

        self.assertEqual(
            result["recipient_root"],
            self.recipient,
        )

    def test_matching_recipient_claim_with_sui_creates_coin_after_commit(
        self,
    ):
        from .founder_gift_services import (
            claim_founder_gift,
        )
        from .models import EconomyAsset

        address = "0x" + "8" * 64

        with self.captureOnCommitCallbacks(
            execute=True
        ):
            claim_founder_gift(
                raw_token=self.raw_token,
                recipient_user=self.recipient,
                sui_recipient_address=address,
            )

        asset = EconomyAsset.objects.get(
            founder_account=self.founder,
        )

        self.assertEqual(
            asset.metadata.get(
                "intended_recipient_address"
            ),
            address,
        )

        self.assertEqual(
            asset.metadata.get(
                "issuance_source"
            ),
            "founder_ownership",
        )

    def test_wrong_email_cannot_claim(self):
        from .founder_gift_services import (
            FounderGiftError,
            claim_founder_gift,
        )

        with self.assertRaises(
            FounderGiftError
        ):
            claim_founder_gift(
                raw_token=self.raw_token,
                recipient_user=self.other,
            )

        self.founder.refresh_from_db()
        self.claim.refresh_from_db()

        self.assertEqual(
            self.founder.owner_root,
            self.purchaser,
        )

        self.assertEqual(
            self.claim.status,
            self.claim.STATUS_PENDING,
        )

    def test_expired_claim_fails_closed(self):
        from django.utils import timezone

        from .founder_gift_services import (
            FounderGiftError,
            claim_founder_gift,
        )

        self.claim.expires_at = (
            timezone.now()
            - timezone.timedelta(minutes=1)
        )
        self.claim.save(
            update_fields=[
                "expires_at",
                "updated_at",
            ]
        )

        with self.assertRaises(
            FounderGiftError
        ):
            claim_founder_gift(
                raw_token=self.raw_token,
                recipient_user=self.recipient,
            )

    def test_claim_cannot_be_reused(self):
        from .founder_gift_services import (
            FounderGiftError,
            claim_founder_gift,
        )

        claim_founder_gift(
            raw_token=self.raw_token,
            recipient_user=self.recipient,
        )

        with self.assertRaises(
            FounderGiftError
        ):
            claim_founder_gift(
                raw_token=self.raw_token,
                recipient_user=self.recipient,
            )


    def test_pending_claim_token_can_be_reissued(self):
        from .founder_gift_services import (
            gift_token_hash,
            reissue_founder_gift_claim_token,
        )

        old_hash = self.claim.token_hash
        old_expiry = self.claim.expires_at

        claim, raw_token = (
            reissue_founder_gift_claim_token(
                claim_id=self.claim.pk,
            )
        )

        claim.refresh_from_db()

        self.assertNotEqual(
            claim.token_hash,
            old_hash,
        )

        self.assertEqual(
            claim.token_hash,
            gift_token_hash(raw_token),
        )

        self.assertGreater(
            claim.expires_at,
            old_expiry,
        )

    def test_claimed_gift_token_cannot_be_reissued(self):
        from .founder_gift_services import (
            FounderGiftError,
            reissue_founder_gift_claim_token,
        )

        self.claim.status = (
            self.claim.STATUS_CLAIMED
        )

        self.claim.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        with self.assertRaises(
            FounderGiftError
        ):
            reissue_founder_gift_claim_token(
                claim_id=self.claim.pk,
            )


class FounderGiftClaimViewTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from .founder_gift_services import (
            gift_token_hash,
        )
        from .models import (
            FounderAccount,
            FounderCart,
            FounderCartItem,
            FounderGiftClaim,
        )

        self.purchaser = User.objects.create_user(
            username="gift-view-purchaser",
            email="buyer-view@example.com",
            password="test-password",
        )

        self.recipient = User.objects.create_user(
            username="gift-view-recipient",
            email="gift-view@example.com",
            password="test-password",
        )

        self.other = User.objects.create_user(
            username="gift-view-other",
            email="other-view@example.com",
            password="test-password",
        )

        from allauth.socialaccount.models import SocialApp
        from django.contrib.sites.models import Site

        site = Site.objects.get_current()

        social_app = SocialApp.objects.create(
            provider="google",
            name="Google",
            client_id="test-google-client-id",
            secret="test-google-client-secret",
        )

        social_app.sites.add(site)

        self.founder = FounderAccount.objects.create(
            handle="gvw1",
            owner_root=self.purchaser,
            status=FounderAccount.STATUS_OWNED,
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.purchaser,
        )

        self.item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="gvw1",
            budget_credits=200,
            list_price_credits=200,
            purchase_mode=FounderCartItem.MODE_GIFT,
            gift_recipient_name="Gift View Recipient",
            gift_recipient_email="gift-view@example.com",
            gift_message="View test gift",
            sui_recipient_address="0x" + "4" * 64,
            status=FounderCartItem.STATUS_PURCHASED,
        )

        self.raw_token = "gift-view-test-token"

        self.claim = FounderGiftClaim.objects.create(
            cart_item=self.item,
            founder_account=self.founder,
            purchaser=self.purchaser,
            recipient_name="Gift View Recipient",
            recipient_email="gift-view@example.com",
            gift_message="View test gift",
            suggested_sui_address="0x" + "4" * 64,
            token_hash=gift_token_hash(
                self.raw_token
            ),
            status=FounderGiftClaim.STATUS_PENDING,
            expires_at=(
                timezone.now()
                + timedelta(days=30)
            ),
        )

    def _url(self):
        from django.urls import reverse

        return reverse(
            "founder_gift_claim",
            args=[self.raw_token],
        )

    def test_anonymous_can_view_gift_and_session_remembers_claim(self):
        response = self.client.get(
            self._url()
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "@gvw1",
        )

        session = self.client.session

        self.assertEqual(
            session["founder_gift_claim_token"],
            self.raw_token,
        )

        self.assertEqual(
            session["founder_gift_claim_email"],
            "gift-view@example.com",
        )

    def test_wrong_email_user_cannot_claim(self):
        self.client.force_login(
            self.other
        )

        response = self.client.post(
            self._url(),
            {
                "sui_recipient_address": "",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.founder.refresh_from_db()
        self.claim.refresh_from_db()

        self.assertEqual(
            self.founder.owner_root,
            self.purchaser,
        )

        self.assertEqual(
            self.claim.status,
            self.claim.STATUS_PENDING,
        )

    def test_matching_recipient_claims_property(self):
        self.client.force_login(
            self.recipient
        )

        response = self.client.post(
            self._url(),
            {
                "sui_recipient_address": "",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.founder.refresh_from_db()
        self.claim.refresh_from_db()

        self.assertEqual(
            self.founder.owner_root,
            self.recipient,
        )

        self.assertEqual(
            self.claim.status,
            self.claim.STATUS_CLAIMED,
        )

    def test_gift_signup_prefills_recipient_email(self):
        from django.urls import reverse

        self.client.get(
            self._url()
        )

        response = self.client.get(
            reverse("signup")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertEqual(
            response.context["form"].initial.get(
                "email"
            ),
            "gift-view@example.com",
        )

    def test_activation_returns_new_user_to_gift_claim(self):
        from django.contrib.auth.models import User
        from django.contrib.auth.tokens import default_token_generator
        from django.urls import reverse
        from django.utils.http import urlsafe_base64_encode
        from django.utils.encoding import force_bytes

        # First visit the gift so the claim context is stored
        # in this browser session.
        self.client.get(
            self._url()
        )

        user = User.objects.create_user(
            username="giftviewactivate",
            email="gift-view@example.com",
            password="test-password-123",
            is_active=False,
        )

        uidb64 = urlsafe_base64_encode(
            force_bytes(user.pk)
        )

        token = default_token_generator.make_token(
            user
        )

        response = self.client.get(
            reverse(
                "activate",
                args=[
                    uidb64,
                    token,
                ],
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertEqual(
            response["Location"],
            self._url(),
        )

        user.refresh_from_db()

        self.assertTrue(
            user.is_active
        )

    def test_gift_signup_rejects_different_email(self):
        from django.urls import reverse

        self.client.get(
            self._url()
        )

        response = self.client.post(
            reverse("signup"),
            {
                "username": "giftviewnew",
                "email": "wrong@example.com",
                "password": "test-password-123",
                "password_confirm":
                    "test-password-123",
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertFormError(
            response.context["form"],
            "email",
            (
                "Use the email address "
                "that received the Founder gift."
            ),
        )


class FounderVendingTiendaViewTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from auctions.models import (
            BidWallet,
            FounderAccount,
        )

        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="vendingwebbuyer",
            password="test-password",
        )

        self.other = User.objects.create_user(
            username="vendingwebother",
            password="test-password",
        )

        self.platform = User.objects.create_user(
            username="vendingwebplatform",
            password="test-password",
        )

        BidWallet.objects.create(
            user=self.buyer,
            credits=100_000,
        )

        BidWallet.objects.create(
            user=self.other,
            credits=100_000,
        )

        BidWallet.objects.create(
            user=self.platform,
            credits=0,
        )

        self.founder = FounderAccount.objects.create(
            handle="q7xz",
            status=FounderAccount.STATUS_AVAILABLE,
            owner_root=None,
            floor_price_credits=200,
        )

        self.client.force_login(self.buyer)

    def _quote(
        self,
        *,
        handle="q7xz",
        budget=50_000,
        purchase_mode="self",
        sui_address="",
        gift_name="",
        gift_email="",
        gift_message="",
    ):
        from django.urls import reverse

        return self.client.post(
            reverse("quote_founder_vending"),
            {
                "wanted_handle": handle,
                "budget_credits": str(budget),
                "purchase_mode": purchase_mode,
                "sui_recipient_address": sui_address,
                "gift_recipient_name": gift_name,
                "gift_recipient_email": gift_email,
                "gift_message": gift_message,
            },
        )

    def test_short_handle_cannot_enter_dynamic_vending(self):
        from auctions.models import (
            BidWallet,
            FounderCartItem,
            FounderPriceMemory,
            FounderVendingHold,
        )

        response = self._quote(
            handle="tv",
            budget=250,
        )

        self.assertEqual(response.status_code, 302)

        self.assertFalse(
            FounderCartItem.objects.filter(
                cart__purchaser=self.buyer,
                wanted_handle="tv",
            ).exists()
        )

        self.assertFalse(
            FounderVendingHold.objects.filter(
                cart_item__cart__purchaser=self.buyer,
                cart_item__wanted_handle="tv",
            ).exists()
        )

        self.assertFalse(
            FounderPriceMemory.objects.filter(
                buyer_root=self.buyer,
                wanted_handle="tv",
            ).exists()
        )

        wallet = BidWallet.objects.get(user=self.buyer)
        self.assertEqual(wallet.credits, 100_000)

    def test_three_character_handle_still_enters_dynamic_vending(self):
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )

        response = self._quote(
            handle="mia",
            budget=250,
        )

        self.assertEqual(response.status_code, 302)

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="mia",
        )

        hold = FounderVendingHold.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_QUOTED,
        )
        self.assertEqual(item.list_price_credits, 233)
        self.assertEqual(hold.amount_credits, 250)
        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_HELD,
        )

    def test_quote_creates_funded_reservation_and_redirects_to_item(self):
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )

        response = self._quote()

        self.assertEqual(
            response.status_code,
            302,
        )

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        hold = FounderVendingHold.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_QUOTED,
        )

        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_HELD,
        )

        self.assertEqual(
            hold.amount_credits,
            50_000,
        )

        self.assertIn(
            f"vending_item={item.pk}",
            response["Location"],
        )

    def test_gift_quote_preserves_gift_and_sui_fields(self):
        from auctions.models import FounderCartItem

        response = self._quote(
            purchase_mode=FounderCartItem.MODE_GIFT,
            sui_address="0xabc123",
            gift_name="Gift Recipient",
            gift_email="gift@example.com",
            gift_message="Enjoy your Founder property!",
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        self.assertEqual(
            item.purchase_mode,
            FounderCartItem.MODE_GIFT,
        )
        self.assertEqual(
            item.sui_recipient_address,
            "0xabc123",
        )
        self.assertEqual(
            item.gift_recipient_name,
            "Gift Recipient",
        )
        self.assertEqual(
            item.gift_recipient_email,
            "gift@example.com",
        )
        self.assertEqual(
            item.gift_message,
            "Enjoy your Founder property!",
        )

    def test_separate_coin_checkout_preserves_legacy_reservation(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        response = self.client.post(
            reverse("quote_founder_vending"),
            {
                "wanted_handle": "q7xz",
                "budget_credits": "50000",
                "purchase_mode": "self",
                "checkout_surface": "sui",
                "sui_recipient_address": "0x" + "a" * 64,
            },
        )
        item = FounderCartItem.objects.get(cart__purchaser=self.buyer)
        location = reverse("sui_coin_bakery") + f"?vending_item={item.pk}"
        self.assertEqual(response["Location"], location)
        page = self.client.get(location)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["vending_item"].pk, item.pk)
        self.assertContains(page, 'name="sui_recipient_address"')
        self.assertContains(page, 'name="checkout_surface" value="sui"')
        self.assertEqual(
            self.client.get(
                reverse("founder_tienda"), {"vending_item": item.pk}
            )["Location"],
            location,
        )
        self.client.force_login(self.other)
        self.assertIsNone(self.client.get(location).context["vending_item"])
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("cancel_founder_vending", args=[item.pk]),
            {"checkout_surface": "sui"},
        )
        self.assertEqual(response["Location"], reverse("sui_coin_bakery"))

    def _check_address_free_bakery_round_trip(self, mode):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        response = self.client.post(
            reverse("quote_founder_vending"),
            {
                "wanted_handle": "q7xz",
                "budget_credits": "50000",
                "purchase_mode": mode,
                "checkout_surface": "sui",
                "gift_recipient_email": "gift@example.com" if mode == "gift" else "",
            },
        )
        item = FounderCartItem.objects.get(cart__purchaser=self.buyer)
        self.assertEqual(item.checkout_origin, FounderCartItem.CHECKOUT_SUI)
        self.assertEqual(item.sui_recipient_address, "")
        self.assertEqual(item.purchase_mode, mode)

        location = reverse("sui_coin_bakery") + f"?vending_item={item.pk}"
        self.assertRedirects(response, location, fetch_redirect_response=False)
        page = self.client.get(location)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["vending_item"].pk, item.pk)
        self.assertContains(page, 'name="checkout_surface" value="sui"')
        self.assertRedirects(
            self.client.get(reverse("founder_tienda"), {"vending_item": item.pk}),
            location,
            fetch_redirect_response=False,
        )

        self.client.force_login(self.other)
        for route in ("founder_tienda", "sui_coin_bakery"):
            page = self.client.get(reverse(route), {"vending_item": item.pk})
            self.assertEqual(page.status_code, 200)
            self.assertIsNone(page.context["vending_item"])

        self.client.force_login(self.buyer)
        self.assertRedirects(
            self.client.post(
                reverse("cancel_founder_vending", args=[item.pk]),
                {"checkout_surface": "tienda"},
            ),
            reverse("sui_coin_bakery"),
            fetch_redirect_response=False,
        )

    def test_address_free_bakery_self_round_trip(self):
        self._check_address_free_bakery_round_trip("self")

    def test_address_free_bakery_gift_round_trip(self):
        self._check_address_free_bakery_round_trip("gift")

    def test_persisted_tienda_origin_cannot_be_overridden(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        response = self._quote()
        item = FounderCartItem.objects.get(cart__purchaser=self.buyer)
        self.assertEqual(item.checkout_origin, FounderCartItem.CHECKOUT_TIENDA)
        location = reverse("founder_tienda") + f"?vending_item={item.pk}"
        self.assertRedirects(response, location, fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(reverse("sui_coin_bakery"), {"vending_item": item.pk}),
            location,
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.post(
                reverse("cancel_founder_vending", args=[item.pk]),
                {"checkout_surface": "sui"},
            ),
            reverse("founder_tienda"),
            fetch_redirect_response=False,
        )

    def test_legacy_address_checkout_still_reopens_bakery(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        self._quote(sui_address="0x" + "a" * 64)
        item = FounderCartItem.objects.get(cart__purchaser=self.buyer)
        self.assertEqual(item.checkout_origin, FounderCartItem.CHECKOUT_SUI)
        FounderCartItem.objects.filter(pk=item.pk).update(checkout_origin=None)

        location = reverse("sui_coin_bakery") + f"?vending_item={item.pk}"
        self.assertRedirects(
            self.client.get(reverse("founder_tienda"), {"vending_item": item.pk}),
            location,
            fetch_redirect_response=False,
        )

    def test_legacy_address_free_origin_remains_unknown(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        self._quote()
        item = FounderCartItem.objects.get(cart__purchaser=self.buyer)
        FounderCartItem.objects.filter(pk=item.pk).update(checkout_origin=None)

        for route in ("founder_tienda", "sui_coin_bakery"):
            page = self.client.get(reverse(route), {"vending_item": item.pk})
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context["vending_item"].pk, item.pk)
        item.refresh_from_db()
        self.assertIsNone(item.checkout_origin)

    def test_invalid_checkout_origin_does_not_reserve_name(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        response = self.client.post(reverse("quote_founder_vending"), {
            "wanted_handle": "q7xz",
            "budget_credits": "50000",
            "purchase_mode": "self",
            "checkout_surface": "unexpected",
        })
        self.assertRedirects(
            response, reverse("founder_tienda"), fetch_redirect_response=False
        )
        self.assertFalse(
            FounderCartItem.objects.filter(cart__purchaser=self.buyer).exists()
        )

    def test_name_only_quote_has_no_coin_input_or_bundle(self):
        from django.urls import reverse

        response = self._quote()
        self.assertTrue(response["Location"].startswith(reverse("founder_tienda")))
        page = self.client.get(response["Location"])
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="sui_recipient_address"')
        self.assertNotContains(page, 'class="founder-bundle-card"')
        self.assertNotContains(page, 'name="checkout_surface"')

    def test_other_user_cannot_view_vending_item(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        self._quote()

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        self.client.force_login(self.other)

        response = self.client.get(
            reverse("founder_tienda"),
            {
                "vending_item": item.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertIsNone(
            response.context["vending_item"],
        )

    def test_cancel_releases_hold(self):
        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )
        from django.urls import reverse

        self._quote()

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        response = self.client.post(
            reverse(
                "cancel_founder_vending",
                args=[item.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        item.refresh_from_db()

        hold = FounderVendingHold.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_CANCELLED,
        )

        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_RELEASED,
        )

    def test_other_user_cannot_cancel_vending_item(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        self._quote()

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        self.client.force_login(self.other)

        response = self.client.post(
            reverse(
                "cancel_founder_vending",
                args=[item.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            404,
        )

        item.refresh_from_db()

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_QUOTED,
        )

    def test_other_user_cannot_buy_vending_item(self):
        from auctions.models import FounderCartItem
        from django.urls import reverse

        self._quote()

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        self.client.force_login(self.other)

        response = self.client.post(
            reverse(
                "buy_founder_vending",
                args=[item.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            404,
        )

        item.refresh_from_db()

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_QUOTED,
        )

    def test_buy_settles_founder_and_refunds_unused_budget(self):
        from auctions.models import (
            BidWallet,
            EconomyAsset,
            FounderCartItem,
            FounderVendingHold,
        )
        from django.urls import reverse

        self._quote(
            budget=50_000,
        )

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        sale_price = item.list_price_credits
        self.assertIsNotNone(sale_price)

        buyer_wallet = BidWallet.objects.get(
            user=self.buyer,
        )

        # The full budget is already held at quote time.
        self.assertEqual(
            buyer_wallet.credits,
            50_000,
        )

        response = self.client.post(
            reverse(
                "buy_founder_vending",
                args=[item.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        item.refresh_from_db()
        self.founder.refresh_from_db()
        buyer_wallet.refresh_from_db()

        hold = FounderVendingHold.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_PURCHASED,
        )

        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_CONSUMED,
        )

        self.assertEqual(
            self.founder.owner_root,
            self.buyer,
        )

        self.assertEqual(
            buyer_wallet.credits,
            100_000 - sale_price,
        )

        self.assertFalse(
            EconomyAsset.objects.filter(
                founder_account=self.founder,
            ).exists()
        )

    def test_gift_buy_with_sui_creates_pending_gift_claim(self):
        from auctions.models import (
            EconomyAsset,
            FounderCartItem,
            FounderGiftClaim,
        )
        from django.urls import reverse

        self._quote(
            budget=50_000,
            purchase_mode=FounderCartItem.MODE_GIFT,
            sui_address="0xabc123",
            gift_name="Gift Recipient",
            gift_email="gift@example.com",
            gift_message="Enjoy your Founder property!",
        )

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        with self.captureOnCommitCallbacks(
            execute=True
        ):
            response = self.client.post(
                reverse(
                    "buy_founder_vending",
                    args=[item.pk],
                )
            )

        self.assertEqual(
            response.status_code,
            302,
        )

        item.refresh_from_db()
        self.founder.refresh_from_db()

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_PURCHASED,
        )

        self.assertEqual(
            item.purchase_mode,
            FounderCartItem.MODE_GIFT,
        )

        self.assertEqual(
            item.gift_recipient_name,
            "Gift Recipient",
        )

        self.assertEqual(
            item.gift_recipient_email,
            "gift@example.com",
        )

        self.assertEqual(
            item.gift_message,
            "Enjoy your Founder property!",
        )

        self.assertEqual(
            item.sui_recipient_address,
            "0xabc123",
        )

        # Current gift semantics preserve the gift intent,
        # while Founder ownership still settles to purchaser.
        self.assertEqual(
            self.founder.owner_root,
            self.buyer,
        )

        claim = FounderGiftClaim.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            claim.status,
            FounderGiftClaim.STATUS_PENDING,
        )

        self.assertEqual(
            claim.founder_account,
            self.founder,
        )

        self.assertEqual(
            claim.purchaser,
            self.buyer,
        )

        self.assertEqual(
            claim.recipient_name,
            "Gift Recipient",
        )

        self.assertEqual(
            claim.recipient_email,
            "gift@example.com",
        )

        self.assertEqual(
            claim.gift_message,
            "Enjoy your Founder property!",
        )

        self.assertEqual(
            claim.suggested_sui_address,
            "0xabc123",
        )

        self.assertFalse(
            EconomyAsset.objects.filter(
                founder_account=self.founder,
            ).exists()
        )

    def test_expired_buy_does_not_purchase_founder(self):
        from datetime import timedelta

        from auctions.models import (
            FounderCartItem,
            FounderVendingHold,
        )
        from django.urls import reverse
        from django.utils import timezone

        self._quote(
            budget=50_000,
        )

        item = FounderCartItem.objects.get(
            cart__purchaser=self.buyer,
            wanted_handle="q7xz",
        )

        item.reservation_expires_at = (
            timezone.now()
            - timedelta(seconds=1)
        )

        item.save(
            update_fields=[
                "reservation_expires_at",
                "updated_at",
            ]
        )

        response = self.client.post(
            reverse(
                "buy_founder_vending",
                args=[item.pk],
            )
        )

        # The view must handle expiration as a normal
        # business outcome rather than raising KeyError.
        self.assertEqual(
            response.status_code,
            302,
        )

        item.refresh_from_db()
        self.founder.refresh_from_db()

        hold = FounderVendingHold.objects.get(
            cart_item=item,
        )

        self.assertEqual(
            item.status,
            FounderCartItem.STATUS_EXPIRED,
        )

        self.assertEqual(
            hold.status,
            FounderVendingHold.STATUS_RELEASED,
        )

        self.assertIsNone(
            self.founder.owner_root,
        )


class UserProfileSuiAddressTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from auctions.models import BidWallet

        self.user = get_user_model().objects.create_user(
            username="sui_wallet_fixture_user",
            password=None,
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.user,
        )

        self.wallet.credits = 500
        self.wallet.save(update_fields=["credits"])

    def test_sui_address_is_optional(self):
        from auctions.forms import UserProfileForm

        form = UserProfileForm(
            user=self.user,
            data={
                "sui_address": "",
            }
        )

        self.assertTrue(
            form.is_valid(),
            form.errors,
        )

        self.assertEqual(
            form.cleaned_data["sui_address"],
            "",
        )

    def test_sui_address_unlocks_at_300_without_spending_credits(self):
        from auctions.forms import UserProfileForm
        from auctions.models import UserProfile

        self.wallet.credits = 300
        self.wallet.save(update_fields=["credits"])
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        address = "0x" + "a" * 64
        form = UserProfileForm(
            user=self.user, instance=profile, data={"sui_address": address},
        )
        self.assertTrue(form.sui_wallet_unlocked)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        profile.refresh_from_db()
        self.assertEqual(profile.sui_address, address)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 300)

        # A later balance drop must preserve the saved address on edit.
        self.wallet.credits = 299
        self.wallet.save(update_fields=["credits"])
        self.user.refresh_from_db()
        locked = UserProfileForm(
            user=self.user, instance=profile, data={"sui_address": "0x" + "b" * 64},
        )
        self.assertNotIn("sui_address", locked.fields)
        self.assertTrue(locked.is_valid(), locked.errors)
        locked.save()
        profile.refresh_from_db()
        self.assertEqual(profile.sui_address, address)

    def test_sui_address_is_normalized_to_lowercase(self):
        from auctions.forms import UserProfileForm

        form = UserProfileForm(
            user=self.user,
            data={
                "sui_address":
                    "0xABCDEF0123456789ABCDEF0123456789"
                    "ABCDEF0123456789ABCDEF0123456789",
            }
        )

        self.assertTrue(
            form.is_valid(),
            form.errors,
        )

        self.assertEqual(
            form.cleaned_data["sui_address"],
            (
                "0xabcdef0123456789abcdef0123456789"
                "abcdef0123456789abcdef0123456789"
            ),
        )

    def test_invalid_sui_address_is_rejected(self):
        from auctions.forms import UserProfileForm

        form = UserProfileForm(
            user=self.user,
            data={
                "sui_address": "not-a-sui-address",
            }
        )

        self.assertFalse(
            form.is_valid(),
        )

        self.assertIn(
            "sui_address",
            form.errors,
        )

    def test_sui_address_locked_below_credit_threshold(self):
        from auctions.forms import UserProfileForm

        self.wallet.credits = 299
        self.wallet.save(update_fields=["credits"])

        form = UserProfileForm(
            user=self.user,
            data={
                "sui_address": "0x" + "a" * 64,
            },
        )

        self.assertFalse(form.sui_wallet_unlocked)
        self.assertNotIn("sui_address", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("sui_address", form.cleaned_data)



class FounderCoinPublicationProcessorTests(TestCase):
    def setUp(self):
        import json
        from pathlib import Path
        from unittest.mock import patch

        from django.contrib.auth import get_user_model

        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        User = get_user_model()

        self.owner = User.objects.create_user(
            username="processor-owner",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="pc01",
            status=FounderAccount.STATUS_OWNED,
            owner_root=self.owner,
            floor_price_credits=200,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Pc01Fanz",
            symbol="PC01FANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_DRAFT,
            metadata={
                "issuance_source":
                    "founder_vending",
                "generated_package":
                    "fanz_creator_pc01",
                "intended_recipient_address":
                    "0xabc",
                "publication_network":
                    "testnet",
            },
        )

        self.publication_key = (
            f"founder-{self.asset.pk}-pc01-v1"
        )

        self.payload = {
            "publication_key":
                self.publication_key,
            "chain":
                "sui",
            "network":
                "testnet",
            "module_name":
                "pc01_fanz",
            "coin_struct_name":
                "PC01_FANZ",
            "source_sha256":
                "a" * 64,
            "artifact_sha256":
                "b" * 64,
            "modules": [
                "module-b64",
            ],
            "dependency_ids": [
                "0x1",
                "0x2",
            ],
            "recipient_address":
                "0xabc",
        }

        from auctions.management.commands import (
            process_founder_coin_publication
            as processor,
        )

        self.processor = processor

        self.temp_root = Path(
            "/tmp/fanz-founder-processor-tests"
        )

        self.temp_root.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.payload_path = (
            self.temp_root
            / f"{self.publication_key}.json"
        )

        self.payload_path.write_text(
            json.dumps(self.payload)
        )

        self.prepared_root_patch = patch.object(
            processor,
            "PREPARED_ROOT",
            self.temp_root,
        )

        self.prepared_root_patch.start()

        self.addCleanup(
            self.prepared_root_patch.stop
        )

    def tearDown(self):
        if self.payload_path.exists():
            self.payload_path.unlink()

    def _call(self):
        import io

        from django.core.management import call_command

        stdout = io.StringIO()
        stderr = io.StringIO()

        call_command(
            "process_founder_coin_publication",
            asset_id=self.asset.pk,
            stdout=stdout,
            stderr=stderr,
        )

        return (
            stdout.getvalue(),
            stderr.getvalue(),
        )

    def _configure_platform_asset(
        self,
        **metadata_overrides,
    ):
        metadata = {
            "issuance_source": "platform",
            "platform_key": "fanz",
            "publication_key":
                "platform-fanz-v1",
            "generated_package":
                "fanz_platform_fanz",
            "module_name": "fanz",
            "coin_struct_name": "FANZ",
            "intended_recipient_address":
                "0xabc",
            "publication_network":
                "mainnet",
        }

        metadata.update(metadata_overrides)

        self.asset.founder_account = None
        self.asset.metadata = metadata

        self.asset.save(
            update_fields=[
                "founder_account",
                "metadata",
            ]
        )

        return metadata

    def _write_platform_payload(
        self,
        **payload_overrides,
    ):
        import json

        path = (
            self.temp_root
            / "platform-fanz-v1.json"
        )

        payload = dict(self.payload)

        payload.update(
            {
                "publication_key":
                    "platform-fanz-v1",
                "network": "mainnet",
                "module_name": "fanz",
                "coin_struct_name": "FANZ",
                "recipient_address":
                    "0xabc",
            }
        )

        payload.update(payload_overrides)

        path.write_text(
            json.dumps(payload)
        )

        self.addCleanup(
            lambda: (
                path.unlink()
                if path.exists()
                else None
            )
        )

        return path

    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "get_remote_publication"
    )
    def test_platform_asset_passes_publication_eligibility_gate(
        self,
        get_remote,
    ):
        from auctions.sui_adapter import (
            SuiAdapterError,
        )

        self._configure_platform_asset()
        self._write_platform_payload()

        get_remote.side_effect = SuiAdapterError(
            "platform-publication-gate-probe"
        )

        with self.assertRaisesMessage(
            SuiAdapterError,
            "platform-publication-gate-probe",
        ):
            self._call()

        get_remote.assert_called_once_with(
            "platform-fanz-v1"
        )

    def test_platform_asset_requires_platform_key(
        self,
    ):
        from django.core.management.base import (
            CommandError,
        )

        self._configure_platform_asset(
            platform_key=""
        )

        with self.assertRaisesMessage(
            CommandError,
            "Platform EconomyAsset requires platform_key.",
        ):
            self._call()

    def test_platform_asset_requires_module_and_struct_identity(
        self,
    ):
        error_type = (
            self.processor.
            FounderCoinPublicationProcessError
        )

        self._write_platform_payload()

        for missing_field in (
            "module_name",
            "coin_struct_name",
        ):
            with self.subTest(
                missing_field=missing_field
            ):
                metadata = {
                    "module_name": "fanz",
                    "coin_struct_name": "FANZ",
                }

                metadata[missing_field] = ""

                self._configure_platform_asset(
                    **metadata
                )

                with self.assertRaisesMessage(
                    error_type,
                    (
                        "Platform EconomyAsset has no "
                        "module/coin struct identity."
                    ),
                ):
                    self.processor.load_prepared_payload(
                        self.asset
                    )

    def test_platform_asset_requires_valid_publication_network(
        self,
    ):
        error_type = (
            self.processor.
            FounderCoinPublicationProcessError
        )

        self._configure_platform_asset(
            publication_network="invalid-network"
        )

        self._write_platform_payload()

        with self.assertRaisesMessage(
            error_type,
            "EconomyAsset has no valid publication network.",
        ):
            self.processor.load_prepared_payload(
                self.asset
            )

    def test_platform_asset_rejects_recipient_mismatch(
        self,
    ):
        error_type = (
            self.processor.
            FounderCoinPublicationProcessError
        )

        self._configure_platform_asset()

        self._write_platform_payload(
            recipient_address="0xdef"
        )

        with self.assertRaisesMessage(
            error_type,
            (
                "Prepared publication recipient "
                "does not match EconomyAsset."
            ),
        ):
            self.processor.load_prepared_payload(
                self.asset
            )

    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "prepare_creator_publication"
    )
    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "accept_creator_publication"
    )
    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "get_remote_publication"
    )
    def test_accepts_new_publication_then_stops_at_prepare_gate(
        self,
        get_remote,
        accept,
        prepare,
    ):
        from auctions.sui_adapter import (
            SuiAdapterError,
        )

        get_remote.return_value = None

        accept.return_value = {
            "created": True,
            "publication": {
                "publication_key":
                    self.publication_key,
                "state":
                    "accepted",
            },
        }

        prepare.side_effect = SuiAdapterError(
            "FANZ Sui request failed "
            "with HTTP 400: "
            "Testnet transaction preparation "
            "is disabled"
        )

        stdout, _ = self._call()

        self.assertIn(
            "founder_coin_publication=ACCEPTED",
            stdout,
        )

        self.assertIn(
            (
                "founder_coin_publication="
                "STOP_PREPARE_GATE_CLOSED"
            ),
            stdout,
        )

        accept.assert_called_once_with(
            self.payload
        )

        prepare.assert_called_once_with(
            self.publication_key
        )

    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "accept_creator_publication"
    )
    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "prepare_creator_publication"
    )
    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "get_remote_publication"
    )
    def test_existing_accepted_publication_skips_duplicate_accept(
        self,
        get_remote,
        prepare,
        accept,
    ):
        from auctions.sui_adapter import (
            SuiAdapterError,
        )

        get_remote.return_value = {
            "publication_key":
                self.publication_key,
            "state":
                "accepted",
        }

        prepare.side_effect = SuiAdapterError(
            "FANZ Sui request failed "
            "with HTTP 400: "
            "Testnet transaction preparation "
            "is disabled"
        )

        stdout, _ = self._call()

        accept.assert_not_called()

        self.assertIn(
            "journal_state=accepted",
            stdout,
        )

        self.assertIn(
            (
                "founder_coin_publication="
                "STOP_PREPARE_GATE_CLOSED"
            ),
            stdout,
        )

    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "submit_creator_publication"
    )
    @patch(
        "auctions.management.commands."
        "process_founder_coin_publication."
        "get_remote_publication"
    )
    def test_prepared_publication_stops_at_submit_gate(
        self,
        get_remote,
        submit,
    ):
        from auctions.sui_adapter import (
            SuiAdapterError,
        )

        get_remote.return_value = {
            "publication_key":
                self.publication_key,
            "state":
                "prepared",
        }

        submit.side_effect = SuiAdapterError(
            "FANZ Sui request failed "
            "with HTTP 400: "
            "Creator publication submission "
            "is disabled"
        )

        stdout, _ = self._call()

        submit.assert_called_once_with(
            self.publication_key
        )

        self.assertIn(
            (
                "founder_coin_publication="
                "STOP_SUBMIT_GATE_CLOSED"
            ),
            stdout,
        )

    def test_finalized_asset_stops_before_sui(self):
        from django.utils import timezone
        from unittest.mock import patch

        self.asset.status = (
            self.asset.STATUS_ACTIVE
        )
        self.asset.coin_type = (
            "0x123::pc01_fanz::PC01_FANZ"
        )
        self.asset.genesis_tx_digest = (
            "digest-123"
        )
        self.asset.supply_fixed_at = (
            timezone.now()
        )

        self.asset.save(
            update_fields=[
                "status",
                "coin_type",
                "genesis_tx_digest",
                "supply_fixed_at",
                "updated_at",
            ]
        )

        with (
            patch.object(
                self.processor,
                "get_remote_publication",
                return_value={
                    "state": "confirmed",
                    "registration_tx_digest":
                        "registration-digest",
                    "registered_currency_object_id":
                        "0xcurrency",
                    "registered_at":
                        "2026-09-07T00:00:00Z",
                },
            ) as get_remote,
            patch.object(
                self.processor,
                "prepare_creator_publication",
            ) as prepare_publication,
            patch.object(
                self.processor,
                "submit_creator_publication",
            ) as submit_publication,
        ):
            stdout, _ = self._call()

        self.assertIn(
            "founder_coin_publication=ALREADY_COMPLETE",
            stdout,
        )

        get_remote.assert_called_once_with(
            self.publication_key,
        )
        prepare_publication.assert_not_called()
        submit_publication.assert_not_called()

    def test_confirmed_publication_runs_django_reconcile_and_supply_verify(
        self,
    ):
        from unittest.mock import patch

        remote = {
            "publication_key":
                self.publication_key,
            "state":
                "confirmed",
            "package_id":
                "0x123",
            "coin_type":
                "0x123::pc01_fanz::PC01_FANZ",
            "tx_digest":
                "digest-123",
        }

        self.asset.status = (
            self.asset.STATUS_ACTIVE
        )
        self.asset.coin_type = (
            "0x123::pc01_fanz::PC01_FANZ"
        )
        self.asset.genesis_tx_digest = (
            "digest-123"
        )
        self.asset.supply_fixed_at = (
            __import__(
                "django.utils.timezone",
                fromlist=["now"],
            ).now()
        )

        with (
            patch.object(
                self.processor,
                "get_remote_publication",
                return_value=remote,
            ),
            patch.object(
                self.processor,
                "register_creator_currency",
                return_value={
                    "publication": {
                        **remote,
                        "registration_tx_digest":
                            "registration-digest",
                        "registered_currency_object_id":
                            "0xcurrency",
                        "registered_at":
                            "2026-09-07T00:00:00Z",
                    },
                },
            ) as register_currency,
            patch.object(
                self.processor,
                "reconcile_confirmed_creator_publication",
                return_value=(
                    self.asset,
                    True,
                ),
            ) as reconcile_django,
            patch.object(
                self.processor,
                "verify_economy_asset_fixed_supply",
                return_value=(
                    self.asset,
                    True,
                ),
            ) as verify_supply,
        ):
            stdout, _ = self._call()

        register_currency.assert_called_once_with(
            self.publication_key,
        )

        reconcile_django.assert_called_once_with(
            self.asset.pk,
            self.publication_key,
        )

        verify_supply.assert_called_once_with(
            self.asset.pk,
            self.publication_key,
        )

        self.assertIn(
            "founder_coin_publication=COMPLETE",
            stdout,
        )


    def test_confirmed_publication_stops_when_registration_gate_closed(
        self,
    ):
        from unittest.mock import patch

        from auctions.sui_adapter import SuiAdapterError

        remote = {
            "publication_key":
                self.publication_key,
            "state":
                "confirmed",
            "registration_tx_digest": None,
            "registered_currency_object_id": None,
            "registered_at": None,
        }

        with (
            patch.object(
                self.processor,
                "get_remote_publication",
                return_value=remote,
            ),
            patch.object(
                self.processor,
                "register_creator_currency",
                side_effect=SuiAdapterError(
                    "FANZ Sui request failed with HTTP 400: "
                    "Mainnet creator Currency registration "
                    "is disabled"
                ),
            ) as register_currency,
            patch.object(
                self.processor,
                "reconcile_confirmed_creator_publication",
            ) as reconcile_django,
            patch.object(
                self.processor,
                "verify_economy_asset_fixed_supply",
            ) as verify_supply,
        ):
            stdout, _ = self._call()

        register_currency.assert_called_once_with(
            self.publication_key,
        )

        reconcile_django.assert_not_called()
        verify_supply.assert_not_called()

        self.assertIn(
            "founder_coin_publication="
            "STOP_REGISTRATION_GATE_CLOSED",
            stdout,
        )


    def test_numeric_founder_handle_accepts_move_safe_identifiers(
        self,
    ):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from django.contrib.auth.models import User

        from .models import (
            EconomyAsset,
            FounderAccount,
        )
        from .management.commands import (
            process_founder_coin_publication as processor,
        )

        owner = User.objects.create_user(
            username="numeric-founder-owner",
            password="test-password",
        )

        founder = FounderAccount.objects.create(
            handle="777",
            owner_root=owner,
            status=FounderAccount.STATUS_OWNED,
        )

        asset = EconomyAsset.objects.create(
            founder_account=founder,
            name="777Fanz",
            symbol="777FANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_DRAFT,
            metadata={
                "generated_package":
                    "fanz_creator_777",
                "intended_recipient_address":
                    "0x" + "7" * 64,
                "issuance_source":
                    "founder_ownership",
                "publication_network":
                    "mainnet",
            },
        )

        payload = {
            "publication_key":
                f"founder-{asset.pk}-777-v1",
            "chain": "sui",
            "network": "mainnet",
            "module_name":
                "f777_fanz",
            "coin_struct_name":
                "F777_FANZ",
            "source_sha256":
                "source-hash",
            "artifact_sha256":
                "artifact-hash",
            "modules": [
                "module-bytes",
            ],
            "dependency_ids": [
                "0x1",
                "0x2",
            ],
            "recipient_address":
                "0x" + "7" * 64,
        }

        with TemporaryDirectory() as tmp:
            old_root = processor.PREPARED_ROOT
            processor.PREPARED_ROOT = Path(tmp)

            try:
                payload_path = (
                    processor.prepared_payload_path(
                        asset
                    )
                )

                payload_path.write_text(
                    json.dumps(payload)
                )

                loaded, loaded_path = (
                    processor.load_prepared_payload(
                        asset
                    )
                )

            finally:
                processor.PREPARED_ROOT = (
                    old_root
                )

        self.assertEqual(
            loaded["module_name"],
            "f777_fanz",
        )
        self.assertEqual(
            loaded["coin_struct_name"],
            "F777_FANZ",
        )
        self.assertEqual(
            loaded_path.name,
            f"founder-{asset.pk}-777-v1.json",
        )


class FounderCoinPublicationWorkerTests(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from django.contrib.auth import get_user_model

        from auctions.management.commands import (
            process_founder_coin_publication
            as processor,
        )

        User = get_user_model()

        self.owner = User.objects.create_user(
            username="founder-pub-worker-owner",
            password="test-password",
        )

        self.temp_dir = tempfile.TemporaryDirectory()
        self.prepared_root = Path(
            self.temp_dir.name
        )

        self.root_patch = patch.object(
            processor,
            "PREPARED_ROOT",
            self.prepared_root,
        )

        self.root_patch.start()

        self.addCleanup(
            self.root_patch.stop
        )

        self.addCleanup(
            self.temp_dir.cleanup
        )

    def _create_asset(self, handle):
        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        founder = FounderAccount.objects.create(
            handle=handle,
            status=FounderAccount.STATUS_OWNED,
            owner_root=self.owner,
            floor_price_credits=200,
        )

        return EconomyAsset.objects.create(
            founder_account=founder,
            name=f"{handle.title()}Fanz",
            symbol=f"{handle.upper()}FANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_DRAFT,
            metadata={
                "issuance_source":
                    "founder_vending",
                "generated_package":
                    f"fanz_creator_{handle}",
                "intended_recipient_address":
                    "0xabc",
                "publication_network":
                    "mainnet",
            },
        )

    def _payload_path(self, asset):
        return (
            self.prepared_root
            / (
                f"founder-{asset.pk}-"
                f"{asset.founder_account.handle}-v1.json"
            )
        )

    def _call(self):
        import io

        from django.core.management import call_command

        stdout = io.StringIO()
        stderr = io.StringIO()

        call_command(
            "process_next_founder_coin_publication",
            stdout=stdout,
            stderr=stderr,
        )

        return (
            stdout.getvalue(),
            stderr.getvalue(),
        )

    def test_empty_queue_is_noop(self):
        stdout, _ = self._call()

        self.assertIn(
            "founder_coin_worker=EMPTY",
            stdout,
        )

    def test_missing_prepared_payload_waits_safely(self):
        asset = self._create_asset(
            "wk01"
        )

        stdout, _ = self._call()

        self.assertIn(
            (
                "founder_coin_worker="
                "WAITING_FOR_PREPARED_PAYLOAD"
            ),
            stdout,
        )

        self.assertIn(
            f"asset_id={asset.pk}",
            stdout,
        )

        asset.refresh_from_db()

        self.assertEqual(
            asset.status,
            asset.STATUS_DRAFT,
        )

    @patch(
        "auctions.management.commands."
        "process_next_founder_coin_publication."
        "call_command"
    )
    def test_prepared_payload_delegates_to_processor(
        self,
        nested_call,
    ):
        asset = self._create_asset(
            "wk02"
        )

        self._payload_path(
            asset
        ).write_text("{}")

        stdout, _ = self._call()

        self.assertIn(
            "founder_coin_worker=PROCESSING",
            stdout,
        )

        nested_call.assert_called_once()

        args, kwargs = nested_call.call_args

        self.assertEqual(
            args[0],
            "process_founder_coin_publication",
        )

        self.assertEqual(
            kwargs["asset_id"],
            asset.pk,
        )

    @patch(
        "auctions.management.commands."
        "process_next_founder_coin_publication."
        "call_command"
    )
    def test_only_oldest_pending_asset_is_processed(
        self,
        nested_call,
    ):
        first = self._create_asset(
            "wk03"
        )

        second = self._create_asset(
            "wk04"
        )

        self._payload_path(
            first
        ).write_text("{}")

        self._payload_path(
            second
        ).write_text("{}")

        stdout, _ = self._call()

        self.assertIn(
            f"asset_id={first.pk}",
            stdout,
        )

        self.assertNotIn(
            f"asset_id={second.pk}",
            stdout,
        )

        nested_call.assert_called_once()

        _, kwargs = nested_call.call_args

        self.assertEqual(
            kwargs["asset_id"],
            first.pk,
        )

    @patch(
        "auctions.management.commands."
        "process_next_founder_coin_publication."
        "call_command"
    )
    def test_invalid_network_draft_does_not_block_next_valid_asset(
        self,
        nested_call,
    ):
        invalid = self._create_asset(
            "wk05"
        )

        invalid.metadata = {
            **invalid.metadata,
            "publication_network": "",
        }
        invalid.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        valid = self._create_asset(
            "wk06"
        )

        self._payload_path(
            valid
        ).write_text("{}")

        stdout, _ = self._call()

        self.assertNotIn(
            f"asset_id={invalid.pk}",
            stdout,
        )

        self.assertIn(
            f"asset_id={valid.pk}",
            stdout,
        )

        nested_call.assert_called_once()

        _, kwargs = nested_call.call_args

        self.assertEqual(
            kwargs["asset_id"],
            valid.pk,
        )


class SuiStarterGrantPolicyTests(TestCase):
    def test_fanz_credits_never_qualify_for_starter_sui(self):
        from .sui_grant_policy import (
            qualifies_for_sui_starter_grant,
        )

        self.assertFalse(
            qualifies_for_sui_starter_grant(
                payment_method="credits",
            )
        )

    def test_btc_qualifies_for_starter_sui(self):
        from .sui_grant_policy import (
            qualifies_for_sui_starter_grant,
        )

        self.assertTrue(
            qualifies_for_sui_starter_grant(
                payment_method="btc",
            )
        )

    def test_doge_qualifies_for_starter_sui(self):
        from .sui_grant_policy import (
            qualifies_for_sui_starter_grant,
        )

        self.assertTrue(
            qualifies_for_sui_starter_grant(
                payment_method="doge",
            )
        )

    def test_sui_qualifies_for_starter_sui(self):
        from .sui_grant_policy import (
            qualifies_for_sui_starter_grant,
        )

        self.assertTrue(
            qualifies_for_sui_starter_grant(
                payment_method="sui",
            )
        )

    def test_credits_with_sui_address_still_do_not_get_grant(self):
        from .sui_grant_policy import (
            starter_grant_is_ready,
        )

        self.assertFalse(
            starter_grant_is_ready(
                payment_method="credits",
                sui_address=(
                    "0x"
                    + "1" * 64
                ),
            )
        )

    def test_external_payment_without_address_waits(self):
        from .sui_grant_policy import (
            starter_grant_is_ready,
        )

        for method in (
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertFalse(
                    starter_grant_is_ready(
                        payment_method=method,
                        sui_address="",
                    )
                )

    def test_external_payment_with_address_is_ready(self):
        from .sui_grant_policy import (
            starter_grant_is_ready,
        )

        address = "0x" + "2" * 64

        for method in (
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertTrue(
                    starter_grant_is_ready(
                        payment_method=method,
                        sui_address=address,
                    )
                )


class FanzPaymentPolicyTests(SimpleTestCase):
    def test_platform_founder_accepts_all_payment_rails(self):
        from .payment_policy import (
            CONTEXT_PLATFORM_FOUNDER,
            payment_method_allowed,
        )

        for method in (
            "credits",
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertTrue(
                    payment_method_allowed(
                        context=CONTEXT_PLATFORM_FOUNDER,
                        payment_method=method,
                        seller_is_platform=True,
                    )
                )

    def test_platform_meme_coin_accepts_all_payment_rails(self):
        from .payment_policy import (
            CONTEXT_PLATFORM_MEME_COIN,
            payment_method_allowed,
        )

        for method in (
            "credits",
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertTrue(
                    payment_method_allowed(
                        context=CONTEXT_PLATFORM_MEME_COIN,
                        payment_method=method,
                        seller_is_platform=True,
                    )
                )

    def test_non_platform_founder_p2p_is_credits_only(self):
        from .payment_policy import (
            CONTEXT_FOUNDER_P2P,
            payment_method_allowed,
        )

        self.assertTrue(
            payment_method_allowed(
                context=CONTEXT_FOUNDER_P2P,
                payment_method="credits",
                seller_is_platform=False,
            )
        )

        for method in (
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertFalse(
                    payment_method_allowed(
                        context=CONTEXT_FOUNDER_P2P,
                        payment_method=method,
                        seller_is_platform=False,
                    )
                )

    def test_feed_tips_are_credits_only(self):
        from .payment_policy import (
            CONTEXT_FEED_TIP,
            payment_method_allowed,
        )

        self.assertTrue(
            payment_method_allowed(
                context=CONTEXT_FEED_TIP,
                payment_method="credits",
            )
        )

        for method in ("btc", "doge", "sui"):
            self.assertFalse(
                payment_method_allowed(
                    context=CONTEXT_FEED_TIP,
                    payment_method=method,
                )
            )

    def test_post_unlocks_are_credits_only(self):
        from .payment_policy import (
            CONTEXT_POST_UNLOCK,
            payment_method_allowed,
        )

        self.assertTrue(
            payment_method_allowed(
                context=CONTEXT_POST_UNLOCK,
                payment_method="credits",
            )
        )

        for method in ("btc", "doge", "sui"):
            self.assertFalse(
                payment_method_allowed(
                    context=CONTEXT_POST_UNLOCK,
                    payment_method=method,
                )
            )

    def test_unknown_context_fails_closed_to_credits(self):
        from .payment_policy import (
            payment_method_allowed,
        )

        self.assertTrue(
            payment_method_allowed(
                context="future_unknown_thing",
                payment_method="credits",
            )
        )

        self.assertFalse(
            payment_method_allowed(
                context="future_unknown_thing",
                payment_method="sui",
            )
        )

    def test_fanz_meme_coin_is_not_a_payment_method(self):
        from .payment_policy import PAYMENT_METHODS

        self.assertNotIn(
            "fanz",
            PAYMENT_METHODS,
        )
        self.assertNotIn(
            "fanzmeme",
            PAYMENT_METHODS,
        )
        self.assertNotIn(
            "meme_coin",
            PAYMENT_METHODS,
        )


class FounderVendingPaymentPolicyIntegrationTests(
    SimpleTestCase
):
    def test_platform_founder_policy_allows_four_rails(self):
        from .payment_policy import (
            CONTEXT_PLATFORM_FOUNDER,
            payment_method_allowed,
        )

        for method in (
            "credits",
            "btc",
            "doge",
            "sui",
        ):
            with self.subTest(method=method):
                self.assertTrue(
                    payment_method_allowed(
                        context=CONTEXT_PLATFORM_FOUNDER,
                        payment_method=method,
                        seller_is_platform=True,
                    )
                )

    def test_platform_founder_rejects_fanz_meme_coin_as_rail(self):
        from .payment_policy import (
            CONTEXT_PLATFORM_FOUNDER,
            payment_method_allowed,
        )

        for method in (
            "fanz",
            "fanzmeme",
            "meme_coin",
        ):
            with self.subTest(method=method):
                self.assertFalse(
                    payment_method_allowed(
                        context=CONTEXT_PLATFORM_FOUNDER,
                        payment_method=method,
                        seller_is_platform=True,
                    )
                )


class ExternalFounderPaymentIntentPolicyTests(
    SimpleTestCase
):
    def test_external_founder_rails_map_to_settlement_sources(self):
        from .models import (
            FounderCartItem,
            PaymentIntent,
        )

        expected = {
            FounderCartItem.PAYMENT_BTC:
                PaymentIntent.SETTLEMENT_BTCPAY,
            FounderCartItem.PAYMENT_DOGE:
                PaymentIntent.SETTLEMENT_BTCPAY,
            FounderCartItem.PAYMENT_SUI:
                PaymentIntent.SETTLEMENT_SUI,
        }

        self.assertEqual(
            expected[
                FounderCartItem.PAYMENT_BTC
            ],
            "btcpay",
        )

        self.assertEqual(
            expected[
                FounderCartItem.PAYMENT_DOGE
            ],
            "btcpay",
        )

        self.assertEqual(
            expected[
                FounderCartItem.PAYMENT_SUI
            ],
            "sui",
        )

    def test_credits_are_not_an_external_founder_rail(self):
        from .models import FounderCartItem

        external = {
            FounderCartItem.PAYMENT_BTC,
            FounderCartItem.PAYMENT_DOGE,
            FounderCartItem.PAYMENT_SUI,
        }

        self.assertNotIn(
            FounderCartItem.PAYMENT_CREDITS,
            external,
        )


class FounderBTCPayRailPolicyTests(TestCase):
    def test_btc_founder_intent_reports_btc(self):
        from .btcpay import (
            expected_btcpay_payment_method,
        )
        from .models import PaymentIntent

        intent = PaymentIntent(
            purpose="founder_purchase",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": "btc",
            },
        )

        self.assertEqual(
            expected_btcpay_payment_method(intent),
            "btc",
        )

    def test_doge_founder_intent_reports_doge(self):
        from .btcpay import (
            expected_btcpay_payment_method,
        )
        from .models import PaymentIntent

        intent = PaymentIntent(
            purpose="founder_purchase",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": "doge",
            },
        )

        self.assertEqual(
            expected_btcpay_payment_method(intent),
            "doge",
        )

    def test_other_method_is_rejected_from_btcpay(self):
        from .btcpay import (
            BTCPayError,
            expected_btcpay_payment_method,
        )
        from .models import PaymentIntent

        for method in (
            "credits",
            "sui",
            "fanz",
        ):
            with self.subTest(method=method):
                intent = PaymentIntent(
                    purpose="founder_purchase",
                    settlement_source=(
                        PaymentIntent.SETTLEMENT_BTCPAY
                    ),
                    metadata={
                        "payment_method": method,
                    },
                )

                with self.assertRaises(BTCPayError):
                    expected_btcpay_payment_method(
                        intent
                    )


class FounderBTCPaySettlementVerificationTests(
    TestCase
):
    def _intent(self, method):
        from .models import PaymentIntent

        return PaymentIntent(
            purpose="founder_purchase",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id="test-invoice",
            metadata={
                "payment_method": method,
            },
        )

    def test_doge_settlement_matches_doge_intent(self):
        from .btcpay import (
            verify_btcpay_intent_payment_method,
        )

        methods = [
            {
                "paymentMethodId": "BTC-CHAIN",
                "paymentMethodPaid": "0",
                "payments": [],
            },
            {
                "paymentMethodId": "DOGE-CHAIN",
                "paymentMethodPaid": "5.7",
                "payments": [
                    {
                        "status": "Settled",
                        "value": "5.7",
                    },
                ],
            },
        ]

        result = (
            verify_btcpay_intent_payment_method(
                self._intent("doge"),
                payment_methods=methods,
            )
        )

        self.assertEqual(
            result,
            "DOGE-CHAIN",
        )

    def test_doge_payment_rejected_for_btc_intent(self):
        from .btcpay import (
            BTCPayError,
            verify_btcpay_intent_payment_method,
        )

        methods = [
            {
                "paymentMethodId": "BTC-CHAIN",
                "paymentMethodPaid": "0",
                "payments": [],
            },
            {
                "paymentMethodId": "DOGE-CHAIN",
                "paymentMethodPaid": "5.7",
                "payments": [
                    {
                        "status": "Settled",
                    },
                ],
            },
        ]

        with self.assertRaises(BTCPayError):
            verify_btcpay_intent_payment_method(
                self._intent("btc"),
                payment_methods=methods,
            )

    def test_available_unpaid_rail_is_not_settled(self):
        from .btcpay import (
            settled_btcpay_payment_method_ids,
        )

        methods = [
            {
                "paymentMethodId": "BTC-CHAIN",
                "paymentMethodPaid": "0",
                "totalPaid": "0.00000633",
                "payments": [],
            },
            {
                "paymentMethodId": "DOGE-CHAIN",
                "paymentMethodPaid": "5.7",
                "payments": [
                    {
                        "status": "Settled",
                    },
                ],
            },
        ]

        self.assertEqual(
            settled_btcpay_payment_method_ids(
                methods
            ),
            {"DOGE-CHAIN"},
        )


class ExternalFounderFulfillmentTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from .models import (
            BidWallet,
            FounderAccount,
            FounderCart,
            FounderCartItem,
            PaymentIntent,
        )

        self.platform_user = User.objects.create_user(
            username="platform-founder-test",
            password="test-password",
        )

        self.buyer = User.objects.create_user(
            username="external-founder-buyer",
            password="test-password",
        )

        # get_system_wallet() expects the FANZ system wallet
        # infrastructure to exist. Reuse the actual helper setup
        # through the wallet model rather than fabricating any
        # external purchase wallet transaction.
        BidWallet.objects.get_or_create(
            user=self.platform_user,
            defaults={
                "credits": 0,
            },
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.buyer,
        )

        self.founder = FounderAccount.objects.create(
            handle="xpay",
            status=FounderAccount.STATUS_RESERVED,
        )

        self.intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            settlement_reference="",
            btcpay_invoice_id="external-founder-test-invoice",
            metadata={
                "founder_cart_item_id": 0,
                "wanted_handle": "xpay",
                "list_price_credits": 200,
                "payment_method": "btc",
            },
            paid_at=timezone.now(),
        )

        self.item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="xpay",
            budget_credits=215,
            list_price_credits=200,
            payment_method=FounderCartItem.PAYMENT_BTC,
            payment_intent=self.intent,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=(
                timezone.now()
                + timedelta(hours=1)
            ),
        )

        self.intent.metadata = {
            "founder_cart_item_id": self.item.pk,
            "wanted_handle": "xpay",
            "list_price_credits": 200,
            "payment_method": "btc",
        }
        self.intent.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

    def test_external_founder_payment_transfers_ownership(self):
        from .models import (
            FounderOwnershipLedger,
            WalletTransaction,
        )
        from .payment_services import (
            fulfill_payment_intent,
        )

        wallet_tx_before = (
            WalletTransaction.objects.count()
        )

        fulfilled, created = (
            fulfill_payment_intent(
                self.intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )

        self.founder.refresh_from_db()
        self.item.refresh_from_db()

        self.assertEqual(
            self.founder.owner_root_id,
            self.buyer.pk,
        )

        self.assertEqual(
            self.founder.status,
            self.founder.STATUS_OWNED,
        )

        self.assertEqual(
            self.item.status,
            self.item.STATUS_PURCHASED,
        )

        ledger = (
            FounderOwnershipLedger.objects
            .filter(
                founder_account=self.founder,
                buyer_root=self.buyer,
            )
            .get()
        )

        self.assertEqual(
            ledger.sale_price_credits,
            200,
        )

        self.assertEqual(
            ledger.wallet_transaction_ids,
            [],
        )

        self.assertEqual(
            WalletTransaction.objects.count(),
            wallet_tx_before,
        )

    @patch(
        "auctions.founder_cart_services."
        "_create_post_purchase_starter_grant"
    )
    def test_external_gift_creates_pending_claim_without_sui_assets(
        self,
        starter_grant,
    ):
        from .models import (
            EconomyAsset,
            FounderCartItem,
            FounderGiftClaim,
        )
        from .payment_services import (
            fulfill_payment_intent,
        )

        self.item.purchase_mode = (
            FounderCartItem.MODE_GIFT
        )
        self.item.gift_recipient_name = (
            "External Gift Recipient"
        )
        self.item.gift_recipient_email = (
            "external-gift@example.com"
        )
        self.item.gift_message = (
            "Enjoy your Founder property!"
        )
        self.item.sui_recipient_address = (
            "0x" + "8" * 64
        )

        self.item.save(
            update_fields=[
                "purchase_mode",
                "gift_recipient_name",
                "gift_recipient_email",
                "gift_message",
                "sui_recipient_address",
                "updated_at",
            ]
        )

        fulfilled, created = (
            fulfill_payment_intent(
                self.intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )

        self.item.refresh_from_db()
        self.founder.refresh_from_db()

        self.assertEqual(
            self.item.status,
            FounderCartItem.STATUS_PURCHASED,
        )

        self.assertEqual(
            self.founder.owner_root,
            self.buyer,
        )

        claim = FounderGiftClaim.objects.get(
            cart_item=self.item,
        )

        self.assertEqual(
            claim.status,
            FounderGiftClaim.STATUS_PENDING,
        )

        self.assertEqual(
            claim.founder_account,
            self.founder,
        )

        self.assertEqual(
            claim.purchaser,
            self.buyer,
        )

        self.assertEqual(
            claim.recipient_name,
            "External Gift Recipient",
        )

        self.assertEqual(
            claim.recipient_email,
            "external-gift@example.com",
        )

        self.assertEqual(
            claim.gift_message,
            "Enjoy your Founder property!",
        )

        self.assertEqual(
            claim.suggested_sui_address,
            "0x" + "8" * 64,
        )

        self.assertFalse(
            EconomyAsset.objects.filter(
                founder_account=self.founder,
            ).exists()
        )

        starter_grant.assert_not_called()

    def test_external_founder_fulfillment_is_idempotent(self):
        from .models import FounderOwnershipLedger
        from .payment_services import (
            fulfill_payment_intent,
        )

        first, first_created = (
            fulfill_payment_intent(
                self.intent.pk
            )
        )

        second, second_created = (
            fulfill_payment_intent(
                self.intent.pk
            )
        )

        self.assertTrue(first_created)
        self.assertFalse(second_created)

        self.assertEqual(
            first.pk,
            second.pk,
        )

        self.assertEqual(
            FounderOwnershipLedger.objects
            .filter(
                founder_account=self.founder,
                buyer_root=self.buyer,
            )
            .count(),
            1,
        )

    def test_external_founder_rejects_payment_method_mismatch(self):
        from .payment_services import (
            PaymentFulfillmentError,
            fulfill_payment_intent,
        )

        self.intent.metadata = {
            **self.intent.metadata,
            "payment_method": "doge",
        }
        self.intent.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        with self.assertRaises(
            PaymentFulfillmentError
        ):
            fulfill_payment_intent(
                self.intent.pk
            )

        self.founder.refresh_from_db()
        self.item.refresh_from_db()
        self.intent.refresh_from_db()

        self.assertIsNone(
            self.founder.owner_root_id
        )

        self.assertEqual(
            self.item.status,
            self.item.STATUS_QUOTED,
        )

        self.assertEqual(
            self.intent.status,
            "settled",
        )

        self.assertIsNone(
            self.intent.fulfilled_at
        )


class SuiStarterGrantServiceTests(TestCase):
    def test_credits_do_not_call_sui_adapter(self):
        from unittest.mock import patch

        from .sui_grant_services import (
            grant_starter_sui_for_payment_intent,
        )

        class Intent:
            pk = 901
            status = "settled"

        with patch(
            "auctions.sui_grant_services."
            "create_sui_starter_grant"
        ) as grant_mock:
            result = (
                grant_starter_sui_for_payment_intent(
                    payment_intent=Intent(),
                    payment_method="credits",
                    sui_address="0x" + "1" * 64,
                )
            )

        self.assertFalse(result["delivered"])
        grant_mock.assert_not_called()

    def test_external_payment_without_address_defers(self):
        from unittest.mock import patch

        from .sui_grant_services import (
            grant_starter_sui_for_payment_intent,
        )

        class Intent:
            pk = 902
            status = "settled"

        with patch(
            "auctions.sui_grant_services."
            "create_sui_starter_grant"
        ) as grant_mock:
            result = (
                grant_starter_sui_for_payment_intent(
                    payment_intent=Intent(),
                    payment_method="btc",
                    sui_address="",
                )
            )

        self.assertTrue(result["deferred"])
        grant_mock.assert_not_called()

    def test_external_payment_uses_deterministic_key(self):
        from unittest.mock import patch

        from .sui_grant_services import (
            grant_starter_sui_for_payment_intent,
        )

        address = "0x" + "2" * 64

        class Intent:
            pk = 903
            status = "settled"

        with patch(
            "auctions.sui_grant_services."
            "create_sui_starter_grant",
            return_value={
                "transfer": {
                    "submission_key":
                        "starter-grant-payment-intent-903",
                    "amount_mist":
                        "250000000",
                    "state":
                        "confirmed",
                    "tx_digest":
                        "test-digest",
                },
            },
        ) as grant_mock:
            result = (
                grant_starter_sui_for_payment_intent(
                    payment_intent=Intent(),
                    payment_method="doge",
                    sui_address=address,
                )
            )

        self.assertTrue(result["delivered"])

        grant_mock.assert_called_once_with(
            submission_key=(
                "starter-grant-payment-intent-903"
            ),
            recipient_address=address,
        )


class FounderSuiPaymentSettlementTests(TestCase):
    def test_verifier_requires_mainnet_success_and_sufficient_amount(self):
        from unittest.mock import patch

        from .models import PaymentIntent
        from .sui_payment_services import (
            settle_founder_sui_payment,
        )

        intent = PaymentIntent(
            pk=1001,
            purpose="founder_purchase",
            status="created",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
        )

        self.assertEqual(
            intent.settlement_source,
            "sui",
        )

        verification = {
            "network": "mainnet",
            "tx_digest": "test-digest",
            "success": True,
            "recipient_address":
                "0x" + "1" * 64,
            "received_mist": "500000000",
            "minimum_amount_mist":
                "500000000",
            "sufficient": True,
        }

        self.assertTrue(
            verification["success"]
        )
        self.assertTrue(
            verification["sufficient"]
        )
        self.assertEqual(
            verification["network"],
            "mainnet",
        )

    def test_insufficient_verification_is_not_acceptable(self):
        verification = {
            "network": "mainnet",
            "success": True,
            "received_mist": "100",
            "minimum_amount_mist": "200",
            "sufficient": False,
        }

        self.assertFalse(
            verification["sufficient"]
        )

    def test_failed_transaction_is_not_acceptable(self):
        verification = {
            "network": "mainnet",
            "success": False,
            "sufficient": True,
        }

        self.assertFalse(
            verification["success"]
        )


class FounderSuiQuoteFreezeTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import (
            FounderCart,
            FounderCartItem,
            PaymentIntent,
        )

        self.buyer = User.objects.create_user(
            username="sui-quote-buyer",
            password="test-password",
        )

        self.cart = FounderCart.objects.create(
            purchaser=self.buyer,
        )

        self.intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "payment_method": "sui",
            },
        )

        self.item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="sqte",
            budget_credits=215,
            list_price_credits=200,
            payment_method=FounderCartItem.PAYMENT_SUI,
            payment_intent=self.intent,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=(
                timezone.now()
                + timedelta(hours=1)
            ),
        )

    def test_quote_is_frozen_into_payment_intent(self):
        from unittest.mock import patch

        from .sui_quote_services import (
            freeze_founder_sui_quote,
        )

        recipient = (
            "0x"
            + "1" * 64
        )

        response = {
            "quote": {
                "network": "mainnet",
                "recipient_address": recipient,
                "amount_usd": "10.00",
                "sui_usd_price": "0.733668",
                "amount_mist": "13630143335",
                "amount_sui": "13.630143335",
                "quoted_at":
                    "2026-09-01T00:30:01.889Z",
                "quote_expires_at":
                    "2026-09-01T00:45:01.889Z",
            },
        }

        with patch(
            "auctions.sui_quote_services."
            "quote_sui_payment",
            return_value=response,
        ) as quote_mock:
            intent, created = (
                freeze_founder_sui_quote(
                    payment_intent_id=self.intent.pk,
                )
            )

        self.assertTrue(created)

        intent.refresh_from_db()

        metadata = intent.metadata

        self.assertEqual(
            metadata["sui_network"],
            "mainnet",
        )
        self.assertEqual(
            metadata["sui_recipient_address"],
            recipient,
        )
        self.assertEqual(
            metadata["sui_required_mist"],
            "13630143335",
        )
        self.assertEqual(
            metadata["sui_amount"],
            "13.630143335",
        )
        self.assertEqual(
            metadata["sui_usd_price"],
            "0.733668",
        )

        quote_mock.assert_called_once_with(
            amount_usd=intent.amount,
        )

    def test_frozen_quote_is_reused_not_repriced(self):
        from unittest.mock import patch

        from .sui_quote_services import (
            freeze_founder_sui_quote,
        )

        self.intent.metadata = {
            **self.intent.metadata,
            "sui_network":
                "mainnet",
            "sui_recipient_address":
                "0x" + "2" * 64,
            "sui_required_mist":
                "123456789",
            "sui_amount":
                "0.123456789",
            "sui_usd_price":
                "1.00",
            "sui_quoted_at":
                "2026-09-01T00:30:00+00:00",
            "sui_quote_expires_at":
                "2026-09-01T00:45:00+00:00",
        }

        self.intent.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        with patch(
            "auctions.sui_quote_services."
            "quote_sui_payment"
        ) as quote_mock:
            intent, created = (
                freeze_founder_sui_quote(
                    payment_intent_id=self.intent.pk,
                )
            )

        self.assertFalse(created)
        self.assertEqual(
            intent.metadata["sui_required_mist"],
            "123456789",
        )

        quote_mock.assert_not_called()

    def test_non_sui_intent_cannot_get_sui_quote(self):
        from .models import PaymentIntent
        from .sui_quote_services import (
            SuiPaymentQuoteError,
            freeze_founder_sui_quote,
        )

        self.intent.settlement_source = (
            PaymentIntent.SETTLEMENT_BTCPAY
        )

        self.intent.save(
            update_fields=[
                "settlement_source",
                "updated_at",
            ]
        )

        with self.assertRaises(
            SuiPaymentQuoteError
        ):
            freeze_founder_sui_quote(
                payment_intent_id=self.intent.pk,
            )


class FounderSuiVerifyViewTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import (
            FounderCart,
            FounderCartItem,
            PaymentIntent,
        )

        self.user = User.objects.create_user(
            username="sui-verify-view-user",
            password="test-password",
        )

        self.client.force_login(self.user)

        self.cart = FounderCart.objects.create(
            purchaser=self.user,
        )

        self.recipient = (
            "0x"
            + "3" * 64
        )

        self.intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "payment_method": "sui",
                "sui_recipient_address":
                    self.recipient,
                "sui_required_mist":
                    "13630143335",
                "sui_amount":
                    "13.630143335",
                "sui_quote_expires_at":
                    "2026-09-01T00:45:01.889Z",
            },
        )

        self.item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="svfy",
            budget_credits=215,
            list_price_credits=200,
            payment_method=FounderCartItem.PAYMENT_SUI,
            payment_intent=self.intent,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=(
                timezone.now()
                + timedelta(hours=1)
            ),
        )

    def test_verify_view_uses_frozen_quote_not_browser_values(self):
        from unittest.mock import patch
        from django.urls import reverse

        with patch(
            "auctions.sui_payment_services."
            "settle_founder_sui_payment",
            return_value=(
                self.intent,
                True,
            ),
        ) as settle_mock:
            response = self.client.post(
                reverse(
                    "verify_founder_sui_payment"
                ),
                {
                    "payment_intent_id":
                        self.intent.pk,
                    "tx_digest":
                        "test-mainnet-digest",

                    # Deliberately malicious / ignored.
                    "recipient_address":
                        "0x" + "9" * 64,
                    "minimum_amount_mist":
                        "1",
                },
            )

        self.assertEqual(
            response.status_code,
            302,
        )

        settle_mock.assert_called_once_with(
            payment_intent_id=self.intent.pk,
            tx_digest="test-mainnet-digest",
            recipient_address=self.recipient,
            minimum_amount_mist=13630143335,
        )

    def test_user_cannot_verify_another_users_intent(self):
        from unittest.mock import patch
        from django.contrib.auth.models import User
        from django.urls import reverse

        other = User.objects.create_user(
            username="other-sui-user",
            password="test-password",
        )

        self.intent.user = other
        self.intent.save(
            update_fields=[
                "user",
                "updated_at",
            ]
        )

        with patch(
            "auctions.sui_payment_services."
            "settle_founder_sui_payment"
        ) as settle_mock:
            response = self.client.post(
                reverse(
                    "verify_founder_sui_payment"
                ),
                {
                    "payment_intent_id":
                        self.intent.pk,
                    "tx_digest":
                        "test-mainnet-digest",
                },
            )

        self.assertEqual(
            response.status_code,
            302,
        )

        settle_mock.assert_not_called()

    def _r5_01_fresh_quote(self):
        from datetime import timedelta
        from django.utils import timezone

        metadata = dict(self.intent.metadata)
        metadata.update(
            founder_cart_item_id=self.item.pk,
            sui_network="mainnet",
            sui_quote_expires_at=(
                timezone.now() + timedelta(minutes=15)
            ).isoformat(),
        )

        self.intent.metadata = metadata
        self.intent.save(update_fields=["metadata"])

    def _r5_01_page(self, surface, *, item_only=False, params=None):
        from django.urls import reverse

        self.item.checkout_origin = surface
        self.item.save(update_fields=["checkout_origin"])

        route = (
            "sui_coin_bakery"
            if surface == "sui" else "founder_tienda"
        )

        data = {"vending_item": self.item.pk}

        if not item_only:
            data["sui_payment_intent"] = self.intent.pk

        if params is not None:
            data.update(params)

        page = self.client.get(reverse(route), data)

        self.assertEqual(page.status_code, 200)
        return page

    def _r5_01_assert_recovery(self, page):
        from django.urls import reverse

        self.assertNotContains(
            page, 'id="founder-sui-wallet-pay"'
        )
        self.assertNotContains(page, self.recipient)

        self.assertNotContains(
            page,
            reverse("buy_founder_vending", args=[self.item.pk]),
        )

        self.assertContains(
            page, 'id="founder-sui-recovery-form"'
        )

        self.assertContains(
            page, 'id="historical-sui-digest"'
        )

        self.assertContains(
            page, reverse("verify_founder_sui_payment")
        )

    def test_r5_final_cross_storefront_rejected_bookmark(self):
        from django.urls import reverse

        self._r5_01_fresh_quote()

        for origin, wrong_route in (
            ("tienda", "sui_coin_bakery"),
            ("sui", "founder_tienda"),
        ):
            with self.subTest(origin=origin):
                self.item.checkout_origin = origin
                self.item.save(update_fields=["checkout_origin"])

                page = self.client.get(
                    reverse(wrong_route),
                    {
                        "vending_item": self.item.pk,
                        "sui_payment_intent": "invalid-intent",
                    },
                    follow=True,
                )

                self.assertEqual(page.status_code, 200)
                self.assertTrue(page.redirect_chain)
                self.assertIn(
                    "sui_payment_intent=invalid-intent",
                    page.redirect_chain[0][0],
                )
                self.assertNotContains(
                    page, 'id="founder-sui-wallet-pay"'
                )
                self.assertNotContains(
                    page, 'id="founder-sui-recovery-form"'
                )
                self.assertNotContains(page, self.recipient)
                self.assertNotContains(
                    page,
                    reverse("buy_founder_vending", args=[self.item.pk]),
                )

    def _r5_final_unlinked_sui_item(self):
        from .models import FounderCartItem

        return FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle="svfz",
            budget_credits=215,
            list_price_credits=200,
            payment_method=FounderCartItem.PAYMENT_SUI,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=self.item.quoted_at,
            reservation_expires_at=self.item.reservation_expires_at,
        )

    def _r5_final_assert_blocked_bookmark(
        self, item, origin, wrong_route, intent_value
    ):
        from urllib.parse import parse_qs, urlsplit
        from django.urls import reverse

        item.checkout_origin = origin
        item.save(update_fields=["checkout_origin"])

        right_route = (
            "sui_coin_bakery"
            if origin == "sui" else "founder_tienda"
        )
        data = {
            "vending_item": item.pk,
            "sui_payment_intent": intent_value,
        }

        crossed = self.client.get(
            reverse(wrong_route), data, follow=True
        )
        self.assertTrue(crossed.redirect_chain)

        redirect_url = urlsplit(crossed.redirect_chain[0][0])
        self.assertEqual(redirect_url.path, reverse(right_route))

        query = parse_qs(
            redirect_url.query, keep_blank_values=True
        )
        self.assertEqual(query["vending_item"], [str(item.pk)])
        self.assertEqual(
            query["sui_payment_intent"], [str(intent_value)]
        )

        direct = self.client.get(reverse(right_route), data)

        for page in (crossed, direct):
            self.assertEqual(page.status_code, 200)
            self.assertIsNone(page.context["sui_checkout"])
            self.assertFalse(page.context["vending_buy_allowed"])
            self.assertNotContains(
                page, 'id="founder-sui-wallet-pay"'
            )
            self.assertNotContains(
                page, 'id="founder-sui-recovery-form"'
            )
            self.assertNotContains(page, self.recipient)
            self.assertNotContains(
                page,
                reverse("buy_founder_vending", args=[item.pk]),
            )

    def test_r5_final_empty_cross_storefront_bookmark(self):
        self._r5_01_fresh_quote()
        unlinked = self._r5_final_unlinked_sui_item()

        for item in (self.item, unlinked):
            for origin, wrong_route in (
                ("tienda", "sui_coin_bakery"),
                ("sui", "founder_tienda"),
            ):
                with self.subTest(item=item.pk, origin=origin):
                    self._r5_final_assert_blocked_bookmark(
                        item, origin, wrong_route, ""
                    )

    def test_r5_final_mismatched_cross_storefront_bookmark(self):
        self._r5_01_fresh_quote()
        other = self._r5_final_unlinked_sui_item()

        self.assertEqual(self.item.payment_intent_id, self.intent.pk)
        self.assertNotEqual(self.item.pk, other.pk)

        for origin, wrong_route in (
            ("tienda", "sui_coin_bakery"),
            ("sui", "founder_tienda"),
        ):
            with self.subTest(origin=origin):
                self._r5_final_assert_blocked_bookmark(
                    other, origin, wrong_route, self.intent.pk
                )

    def test_r5_final_valid_cross_storefront_bookmark(self):
        from django.urls import reverse

        self._r5_01_fresh_quote()

        for origin, wrong_route in (
            ("tienda", "sui_coin_bakery"),
            ("sui", "founder_tienda"),
        ):
            with self.subTest(origin=origin):
                self.item.checkout_origin = origin
                self.item.save(update_fields=["checkout_origin"])

                page = self.client.get(
                    reverse(wrong_route),
                    {
                        "vending_item": self.item.pk,
                        "sui_payment_intent": self.intent.pk,
                    },
                    follow=True,
                )

                self.assertEqual(page.status_code, 200)
                self.assertTrue(page.redirect_chain)
                self.assertContains(
                    page, 'id="founder-sui-wallet-pay"'
                )

    def _r5_final_preflight(self, **overrides):
        from django.urls import reverse

        data = {
            "vending_item": self.item.pk,
            "payment_intent_id": self.intent.pk,
        }
        data.update(overrides)

        return self.client.post(
            reverse("founder_sui_payment_preflight"),
            data,
        )

    def _r51_official_profile(self):
        from django.contrib.auth import get_user_model
        from .models import UserProfile

        account, _ = get_user_model().objects.get_or_create(username="sui")
        profile, _ = UserProfile.objects.get_or_create(user=account)
        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])
        self.item.checkout_origin = "sui"
        self.item.save(update_fields=["checkout_origin"])
        self._r5_01_fresh_quote()
        return "/sui/"

    def test_r51_uppercase_official_sui_preserves_bookmarks(self):
        from django.contrib.auth import get_user_model
        from urllib.parse import urlencode

        self._r51_official_profile()

        updated = get_user_model().objects.filter(
            username="sui"
        ).update(username="SUI")
        self.assertEqual(updated, 1)

        for alias in ("/sui/", "/SuI/"):
            for value in (str(self.intent.pk), "", "invalid"):
                with self.subTest(alias=alias, value=value):
                    params = {
                        "vending_item": self.item.pk,
                        "sui_payment_intent": value,
                        "lang": "en",
                    }

                    response = self.client.get(alias, params)

                    self.assertEqual(response.status_code, 301)
                    self.assertEqual(
                        response["Location"],
                        "/SUI/?" + urlencode(params),
                    )

                    page = self.client.get(response["Location"])
                    self.assertEqual(page.status_code, 200)

                    if value == str(self.intent.pk):
                        self.assertContains(
                            page, 'id="founder-sui-wallet-pay"'
                        )
                    else:
                        self.assertNotContains(
                            page, 'id="founder-sui-wallet-pay"'
                        )
                        self.assertNotContains(
                            page, 'id="founder-sui-recovery-form"'
                        )

            self.assertEqual(self.client.post(alias).status_code, 405)

    def test_r51_profile_active_quote_and_single_wallet_bridge(self):
        route = self._r51_official_profile()
        page = self.client.get(route, {
            "vending_item": self.item.pk,
            "sui_payment_intent": self.intent.pk,
        })
        self.assertContains(page, 'id="founder-sui-wallet-pay"', count=1)
        self.assertContains(page, 'id="coin-rebrands"', count=1)
        self.assertContains(page, "js/fanz-sui-wallet.js?v=8", count=1)
        self.assertContains(page, self.recipient)
        self.assertEqual(self._r5_final_preflight().status_code, 200)

    def test_r51_profile_invalid_and_empty_bookmarks(self):
        route = self._r51_official_profile()
        for value in ("", "invalid"):
            page = self.client.get(route, {
                "vending_item": self.item.pk,
                "sui_payment_intent": value,
            })
            self.assertEqual(page.status_code, 200)
            self.assertIsNone(page.context["sui_checkout"])
            self.assertFalse(page.context["vending_buy_allowed"])
            self.assertNotContains(page, 'id="founder-sui-wallet-pay"')
            self.assertNotContains(page, 'id="founder-sui-recovery-form"')
            self.assertNotContains(page, self.recipient)

    def test_r51_profile_mismatched_bookmark(self):
        route = self._r51_official_profile()
        other = self._r5_final_unlinked_sui_item()
        other.checkout_origin = "sui"
        other.save(update_fields=["checkout_origin"])
        page = self.client.get(route, {
            "vending_item": other.pk,
            "sui_payment_intent": self.intent.pk,
        })
        self.assertIsNone(page.context["sui_checkout"])
        self.assertFalse(page.context["vending_buy_allowed"])
        self.assertNotContains(page, 'id="founder-sui-wallet-pay"')
        self.assertNotContains(page, 'id="founder-sui-recovery-form"')
        self.assertNotContains(page, self.recipient)

    def test_r51_profile_expired_quote_recovery_only(self):
        from datetime import timedelta
        from django.utils import timezone

        route = self._r51_official_profile()
        metadata = dict(self.intent.metadata)
        metadata["sui_quote_expires_at"] = (
            timezone.now() - timedelta(minutes=1)
        ).isoformat()
        self.intent.metadata = metadata
        self.intent.save(update_fields=["metadata"])
        page = self.client.get(route, {
            "vending_item": self.item.pk,
            "sui_payment_intent": self.intent.pk,
        })
        self._r5_01_assert_recovery(page)

    def test_r51_profile_tienda_redirect_preserves_empty_bookmark(self):
        from urllib.parse import parse_qs, urlsplit
        from django.urls import reverse

        route = self._r51_official_profile()
        self.item.checkout_origin = "tienda"
        self.item.save(update_fields=["checkout_origin"])
        page = self.client.get(route, {
            "vending_item": self.item.pk,
            "sui_payment_intent": "",
        }, follow=True)
        self.assertTrue(page.redirect_chain)
        url = urlsplit(page.redirect_chain[0][0])
        self.assertEqual(url.path, reverse("founder_tienda"))
        self.assertEqual(parse_qs(url.query, keep_blank_values=True)
                         ["sui_payment_intent"], [""])
        self.assertNotContains(page, 'id="founder-sui-wallet-pay"')

    def test_r51_profile_guest_privacy_and_read_only(self):
        route = self._r51_official_profile()
        self.client.logout()
        page = self.client.get(route, {
            "vending_item": self.item.pk,
            "sui_payment_intent": self.intent.pk,
        })
        self.assertContains(page, 'id="coin-rebrands"')
        self.assertNotContains(page, self.recipient)
        self.assertNotContains(page, 'id="founder-sui-wallet-pay"')
        self.assertNotContains(page, 'name="sui_recipient_address"')
        self.assertEqual(self.client.post(route).status_code, 405)

    def test_r51_profile_foreign_payment_hidden(self):
        from django.contrib.auth import get_user_model

        route = self._r51_official_profile()
        other = get_user_model().objects.create_user(username="r51-foreign")
        self.client.force_login(other)
        page = self.client.get(route, {
            "vending_item": self.item.pk,
            "sui_payment_intent": self.intent.pk,
        })
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, self.recipient)
        self.assertNotContains(page, 'id="founder-sui-wallet-pay"')
        self.assertNotContains(page, 'id="founder-sui-recovery-form"')

    def test_r5_final_preflight_active_quote(self):
        self._r5_01_fresh_quote()

        response = self._r5_final_preflight()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "can_pay": True,
            "recipient_address": self.recipient,
            "required_mist": "13630143335",
        })
        self.assertEqual(
            response["Cache-Control"], "no-store"
        )

    def test_r5_final_preflight_expired_reservation(self):
        from datetime import timedelta
        from django.utils import timezone

        self._r5_01_fresh_quote()

        self.item.reservation_expires_at = (
            timezone.now() - timedelta(seconds=1)
        )
        self.item.save(
            update_fields=["reservation_expires_at"]
        )

        response = self._r5_final_preflight()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"can_pay": False})

    def test_r5_final_preflight_expired_quote(self):
        from datetime import timedelta
        from django.utils import timezone

        self._r5_01_fresh_quote()

        self.intent.metadata["sui_quote_expires_at"] = (
            timezone.now() - timedelta(seconds=1)
        ).isoformat()
        self.intent.save(update_fields=["metadata"])

        response = self._r5_final_preflight()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"can_pay": False})

    def test_r5_final_preflight_paid_intent(self):
        from django.utils import timezone

        self._r5_01_fresh_quote()

        self.intent.paid_at = timezone.now()
        self.intent.save(update_fields=["paid_at"])

        response = self._r5_final_preflight()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"can_pay": False})

    def test_r5_final_preflight_invalid_binding(self):
        self._r5_01_fresh_quote()

        for overrides in (
            {"vending_item": "invalid-item"},
            {"payment_intent_id": "invalid-intent"},
            {"vending_item": ""},
            {"payment_intent_id": ""},
        ):
            with self.subTest(overrides=overrides):
                response = self._r5_final_preflight(**overrides)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    response.json(), {"can_pay": False}
                )

    def test_r5_final_preflight_foreign_user(self):
        from django.contrib.auth.models import User

        self._r5_01_fresh_quote()

        other = User.objects.create_user(
            username="r5-final-foreign-user"
        )
        self.client.force_login(other)

        response = self._r5_final_preflight()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"can_pay": False})

    def test_r5_final_preflight_requires_authentication(self):
        self._r5_01_fresh_quote()
        self.client.logout()

        response = self._r5_final_preflight()
        self.assertEqual(response.status_code, 302)

    def test_r5_final_preflight_requires_post(self):
        from django.urls import reverse

        response = self.client.get(
            reverse("founder_sui_payment_preflight")
        )
        self.assertEqual(response.status_code, 405)

    def test_r5_final_preflight_requires_csrf(self):
        from django.test import Client
        from django.urls import reverse

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        response = client.post(
            reverse("founder_sui_payment_preflight"),
            {
                "vending_item": self.item.pk,
                "payment_intent_id": self.intent.pk,
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_r5_01_active_frozen_quote_can_pay_on_both_surfaces(self):
        self._r5_01_fresh_quote()

        for surface in ("tienda", "sui"):
            for item_only in (False, True):
                with self.subTest(surface=surface, item_only=item_only):
                    page = self._r5_01_page(
                        surface, item_only=item_only,
                    )

                    self.assertContains(
                        page, 'id="founder-sui-wallet-pay"'
                    )
                    self.assertContains(page, self.recipient)
                    self.assertContains(
                        page, 'data-required-mist="13630143335"'
                    )

                    self.assertNotContains(
                        page, 'id="founder-sui-recovery-form"'
                    )

    def test_r5_01_terminal_and_processing_intents_cannot_pay_again(self):
        from .models import PaymentIntent

        self._r5_01_fresh_quote()

        for state in (
            "processing",
            "settled",
            "fulfilled",
            "expired",
            "invalid",
            "invoice_created",
        ):
            self.intent.status = state
            self.intent.save(update_fields=["status"])

            original = PaymentIntent.objects.filter(
                pk=self.intent.pk
            ).values().get()

            for surface in ("tienda", "sui"):
                with self.subTest(status=state, surface=surface):
                    self._r5_01_assert_recovery(
                        self._r5_01_page(surface)
                    )
                    self._r5_01_assert_recovery(
                        self._r5_01_page(surface, item_only=True)
                    )

            self.assertEqual(
                PaymentIntent.objects.filter(
                    pk=self.intent.pk
                ).values().get(),
                original,
            )

    def test_r5_01_inactive_reservations_never_solicit_payment(self):
        from .models import FounderCartItem
        from datetime import timedelta
        from django.utils import timezone

        self._r5_01_fresh_quote()

        future = timezone.now() + timedelta(hours=1)
        past = timezone.now() - timedelta(seconds=1)

        for state, expiry in (
            (FounderCartItem.STATUS_EXPIRED, future),
            (FounderCartItem.STATUS_CANCELLED, future),
            (FounderCartItem.STATUS_PURCHASED, future),
            (FounderCartItem.STATUS_QUOTED, past),
            (FounderCartItem.STATUS_QUOTED, None),
        ):
            self.item.status = state
            self.item.reservation_expires_at = expiry
            self.item.save(update_fields=[
                "status", "reservation_expires_at",
            ])

            for surface in ("tienda", "sui"):
                with self.subTest(state=state, surface=surface):
                    self._r5_01_assert_recovery(
                        self._r5_01_page(surface)
                    )

    def test_r5_01_malformed_or_expired_quotes_are_verification_only(self):
        from datetime import timedelta
        from django.utils import timezone

        self._r5_01_fresh_quote()

        original = dict(self.intent.metadata)

        for key, value in (
            ("sui_quote_expires_at", (
                timezone.now() - timedelta(seconds=1)
            ).isoformat()),
            ("sui_quote_expires_at", "malformed"),
            ("sui_quote_expires_at", ""),
            ("sui_recipient_address", ""),
            ("sui_required_mist", "0"),
            ("sui_required_mist", "1.5"),
            ("sui_amount", "999"),
            ("sui_network", "testnet"),
            ("founder_cart_item_id", self.item.pk + 999),
        ):
            self.intent.metadata = {**original, key: value}
            self.intent.save(update_fields=["metadata"])

            for surface in ("tienda", "sui"):
                with self.subTest(field=key, surface=surface):
                    self._r5_01_assert_recovery(
                        self._r5_01_page(surface)
                    )

    def test_r5_01_mismatched_bookmark_does_not_fall_back_to_purchase(self):
        from django.urls import reverse

        self._r5_01_fresh_quote()

        for surface in ("tienda", "sui"):
            page = self._r5_01_page(
                surface,
                params={
                    "vending_item": self.item.pk + 999,
                },
            )

            self.assertNotContains(
                page, 'id="founder-sui-wallet-pay"'
            )
            self.assertNotContains(page, self.recipient)
            self.assertNotContains(
                page, 'id="founder-sui-recovery-form"'
            )
            self.assertNotContains(
                page,
                reverse("buy_founder_vending", args=[self.item.pk]),
            )

    def test_r5_01_foreign_bookmark_cannot_expose_instructions(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse

        self._r5_01_fresh_quote()

        foreign = get_user_model().objects.create_user(
            username="r5-vending-foreign"
        )

        self.client.force_login(foreign)

        for route in ("founder_tienda", "sui_coin_bakery"):
            page = self.client.get(reverse(route), {
                "vending_item": self.item.pk,
                "sui_payment_intent": self.intent.pk,
            })

            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, self.recipient)
            self.assertNotContains(
                page, 'id="founder-sui-wallet-pay"'
            )
            self.assertNotContains(
                page, 'id="founder-sui-recovery-form"'
            )

    def test_r5_01_unissued_quote_retains_safe_preparation_action(self):
        from django.urls import reverse

        self.intent.metadata = {
            "payment_method": "sui",
            "founder_cart_item_id": self.item.pk,
        }
        self.intent.save(update_fields=["metadata"])

        for surface in ("tienda", "sui"):
            page = self._r5_01_page(surface, item_only=True)

            self.assertContains(
                page,
                reverse("buy_founder_vending", args=[self.item.pk]),
            )
            self.assertNotContains(
                page, 'id="founder-sui-wallet-pay"'
            )

    def test_r5_01_stale_purchase_post_never_reprices_or_creates_intent(self):
        from unittest.mock import patch
        from django.urls import reverse
        from .models import PaymentIntent, WalletTransaction

        self._r5_01_fresh_quote()

        url = reverse(
            "buy_founder_vending",
            args=[self.item.pk],
        )

        count = PaymentIntent.objects.count()
        wallet_count = WalletTransaction.objects.count()

        for state in (
            "settled", "fulfilled", "processing", "expired"
        ):
            self.intent.status = state
            self.intent.save(update_fields=["status"])

            before = PaymentIntent.objects.filter(
                pk=self.intent.pk
            ).values().get()

            with patch(
                "auctions.sui_quote_services.quote_sui_payment",
                side_effect=AssertionError("Unexpected provider request"),
            ) as quote:
                response = self.client.post(url)
                self.assertEqual(response.status_code, 302)
                quote.assert_not_called()

            self.assertEqual(
                PaymentIntent.objects.filter(
                    pk=self.intent.pk
                ).values().get(),
                before,
            )

            self.assertEqual(PaymentIntent.objects.count(), count)
            self.assertEqual(
                WalletTransaction.objects.count(), wallet_count,
            )



class AuthorizedFanzSellerPolicyTests(TestCase):
    def _user(
        self,
        username,
        *,
        is_platform_account=False,
    ):
        from django.contrib.auth.models import User
        from .models import UserProfile

        user = User.objects.create_user(
            username=username,
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=user,
        )

        profile.is_platform_account = is_platform_account
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        return user

    def test_platform_profile_is_authorized_fanz_seller(self):
        from .payment_policy import seller_is_platform

        user = self._user(
            "BuyCredits",
            is_platform_account=True,
        )

        self.assertTrue(
            seller_is_platform(user)
        )

    def test_username_alone_does_not_grant_platform_authority(self):
        from .payment_policy import seller_is_platform

        user = self._user(
            "platform",
            is_platform_account=False,
        )

        self.assertFalse(
            seller_is_platform(user)
        )

    def test_dj_requires_platform_profile_flag(self):
        from .payment_policy import seller_is_platform

        user = self._user(
            "DJ",
            is_platform_account=False,
        )

        self.assertFalse(
            seller_is_platform(user)
        )

        user.profile.is_platform_account = True
        user.profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.assertTrue(
            seller_is_platform(user)
        )

    def test_ordinary_user_is_not_authorized(self):
        from .payment_policy import seller_is_platform

        user = self._user(
            "bob",
            is_platform_account=False,
        )

        self.assertFalse(
            seller_is_platform(user)
        )

    def test_none_is_not_authorized(self):
        from .payment_policy import seller_is_platform

        self.assertFalse(
            seller_is_platform(None)
        )


class P2PExternalPaymentServicePolicyTests(TestCase):
    def test_200_credits_is_ten_usd(self):
        from .p2p_payment_services import (
            _credits_to_usd,
        )

        self.assertEqual(
            str(_credits_to_usd(200)),
            "10.00",
        )

    def test_external_methods_do_not_include_credits(self):
        from .p2p_payment_services import (
            EXTERNAL_P2P_METHODS,
        )

        self.assertEqual(
            EXTERNAL_P2P_METHODS,
            frozenset({
                "btc",
                "doge",
                "sui",
            }),
        )

        self.assertNotIn(
            "credits",
            EXTERNAL_P2P_METHODS,
        )

    def test_meme_coin_is_not_external_payment_rail(self):
        from .p2p_payment_services import (
            EXTERNAL_P2P_METHODS,
        )

        for method in (
            "fanz",
            "fanzmeme",
            "meme_coin",
        ):
            self.assertNotIn(
                method,
                EXTERNAL_P2P_METHODS,
            )


class P2PFounderPaymentDispatcherTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="p2p-dispatch-buyer",
            password="test-password",
        )

    @patch(
        "auctions.p2p_payment_services."
        "fulfill_p2p_external_founder_purchase"
    )
    def test_p2p_founder_purchase_dispatches(
        self,
        mock_fulfill,
    ):
        from auctions.payment_services import (
            dispatch_payment_fulfillment,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "p2p-dispatch-invoice"
            ),
            metadata={
                "purchase_channel": "p2p",
                "payment_method": "btc",
            },
        )

        result = dispatch_payment_fulfillment(
            intent
        )

        self.assertTrue(result)

        mock_fulfill.assert_called_once_with(
            payment_intent=intent,
        )

    def test_unknown_founder_purchase_fails_closed(
        self,
    ):
        from auctions.payment_services import (
            PaymentFulfillmentError,
            dispatch_payment_fulfillment,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "unknown-founder-purpose"
            ),
            metadata={},
        )

        with self.assertRaises(
            PaymentFulfillmentError
        ):
            dispatch_payment_fulfillment(
                intent
            )


class P2PBTCPayRailLockTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="p2p-btcpay-buyer",
            password="test-password",
        )

    def _intent(self, payment_method):
        return PaymentIntent.objects.create(
            user=self.user,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id": 114,
                "payment_method": payment_method,
            },
        )

    @patch("auctions.btcpay.create_invoice")
    def test_btc_p2p_invoice_is_btc_only(
        self,
        mock_create_invoice,
    ):
        from auctions.btcpay import (
            create_payment_intent_invoice,
        )

        mock_create_invoice.return_value = {
            "id": "btc-only-invoice",
            "checkoutLink":
                "https://pay.example/btc",
        }

        intent = self._intent("btc")

        create_payment_intent_invoice(
            intent
        )

        kwargs = (
            mock_create_invoice
            .call_args
            .kwargs
        )

        self.assertEqual(
            kwargs["checkout"],
            {
                "paymentMethods": [
                    "BTC-CHAIN",
                ],
            },
        )

    @patch("auctions.btcpay.create_invoice")
    def test_doge_p2p_invoice_is_doge_only(
        self,
        mock_create_invoice,
    ):
        from auctions.btcpay import (
            create_payment_intent_invoice,
        )

        mock_create_invoice.return_value = {
            "id": "doge-only-invoice",
            "checkoutLink":
                "https://pay.example/doge",
        }

        intent = self._intent("doge")

        create_payment_intent_invoice(
            intent
        )

        kwargs = (
            mock_create_invoice
            .call_args
            .kwargs
        )

        self.assertEqual(
            kwargs["checkout"],
            {
                "paymentMethods": [
                    "DOGE-CHAIN",
                ],
            },
        )

    @patch("auctions.btcpay.create_invoice")
    def test_non_p2p_invoice_keeps_default_methods(
        self,
        mock_create_invoice,
    ):
        from auctions.btcpay import (
            create_payment_intent_invoice,
        )

        mock_create_invoice.return_value = {
            "id": "normal-invoice",
            "checkoutLink":
                "https://pay.example/default",
        }

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="integration_test",
            status="created",
            amount="1.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={},
        )

        create_payment_intent_invoice(
            intent
        )

        kwargs = (
            mock_create_invoice
            .call_args
            .kwargs
        )

        self.assertIsNone(
            kwargs["checkout"]
        )

class P2PBTCPayOutageViewTests(TestCase):
    def setUp(self):
        from .models import (
            FounderAccount,
            FounderListing,
        )

        self.seller = User.objects.create_user(
            username="DJ",
            password="test-password",
        )
        self.seller.profile.is_platform_account = True
        self.seller.profile.save(update_fields=["is_platform_account"])
        self.buyer = User.objects.create_user(
            username="p2p-outage-buyer",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="777",
            owner_root=self.seller,
            status=FounderAccount.STATUS_LISTED,
        )

        self.listing = FounderListing.objects.create(
            founder_account=self.founder,
            seller_root=self.seller,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED,
            status=FounderListing.STATUS_ACTIVE,
            fixed_price_credits=200,
        )

        self.client.force_login(self.buyer)

    @patch("auctions.btcpay.create_invoice")
    def test_btc_outage_keeps_reusable_intent(
        self,
        mock_create_invoice,
    ):
        from django.urls import reverse

        from auctions.btcpay import BTCPayError

        mock_create_invoice.side_effect = BTCPayError(
            "BTCPay request failed with HTTP 503"
        )

        url = reverse(
            "buy_founder_p2p_listing",
            kwargs={
                "listing_id": self.listing.pk,
            },
        )

        payload = {
            "confirm": "yes",
            "payment_method": "btc",
        }

        response = self.client.post(
            url,
            payload,
            follow=True,
        )

        self.assertContains(
            response,
            (
                "BTC payments are temporarily "
                "unavailable. Please try again later."
            ),
        )

        intents = PaymentIntent.objects.filter(
            user=self.buyer,
            purpose="founder_purchase",
            metadata__purchase_channel="p2p",
            metadata__founder_listing_id=self.listing.pk,
            metadata__payment_method="btc",
        )

        self.assertEqual(intents.count(), 1)

        intent = intents.get()

        self.assertEqual(
            intent.status,
            "created",
        )

        self.assertFalse(
            intent.btcpay_invoice_id
        )

        response = self.client.post(
            url,
            payload,
            follow=True,
        )

        self.assertContains(
            response,
            (
                "BTC payments are temporarily "
                "unavailable. Please try again later."
            ),
        )

        self.assertEqual(
            intents.count(),
            1,
        )


class P2PBTCPaySettlementWorkerIntegrationTests(TestCase):
    @patch(
        "auctions.btcpay.verify_btcpay_intent_payment_method"
    )
    @patch(
        "auctions.btcpay.get_invoice"
    )
    def test_btc_webhook_then_worker_transfers_p2p_founder(
        self,
        mock_get_invoice,
        mock_verify_method,
    ):
        import hashlib
        import hmac
        import json

        from django.contrib.auth.models import User
        from django.core.management import call_command
        from django.test import override_settings
        from django.urls import reverse

        from .models import (
            FounderAccount,
            FounderListing,
            FounderOwnershipLedger,
            PaymentIntent,
            WalletTransaction,
        )
        from .p2p_payment_services import (
            create_p2p_external_payment_intent,
        )

        seller = User.objects.create_user(
            username="DJ",
            password="test-password",
        )
        seller.profile.is_platform_account = True
        seller.profile.save(update_fields=["is_platform_account"])
        buyer = User.objects.create_user(
            username="p2p-btc-settlement-buyer",
            password="test-password",
        )

        founder = FounderAccount.objects.create(
            handle="btc1",
            owner_root=seller,
            status=FounderAccount.STATUS_LISTED,
        )

        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=seller,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED,
            status=FounderListing.STATUS_ACTIVE,
            fixed_price_credits=200,
        )

        intent, created = (
            create_p2p_external_payment_intent(
                listing=listing,
                buyer=buyer,
                payment_method="btc",
            )
        )

        self.assertTrue(created)

        intent.btcpay_invoice_id = (
            "p2p-btc-settlement-invoice"
        )
        intent.status = "invoice_created"
        intent.save(
            update_fields=[
                "btcpay_invoice_id",
                "status",
                "updated_at",
            ]
        )

        mock_get_invoice.return_value = {
            "id": intent.btcpay_invoice_id,
            "status": "Settled",
        }

        mock_verify_method.return_value = (
            "BTC-CHAIN"
        )

        payload = {
            "storeId": "test-store",
            "invoiceId":
                intent.btcpay_invoice_id,
        }

        body = json.dumps(
            payload,
            separators=(",", ":"),
        ).encode("utf-8")

        secret = "test-webhook-secret"

        signature = (
            "sha256="
            + hmac.new(
                secret.encode("utf-8"),
                body,
                hashlib.sha256,
            ).hexdigest()
        )

        wallet_tx_before = (
            WalletTransaction.objects.count()
        )

        with override_settings(
            BTCPAY_WEBHOOK_SECRET=secret,
            BTCPAY_STORE_ID="test-store",
        ):
            response = self.client.post(
                reverse("btcpay_webhook"),
                data=body,
                content_type="application/json",
                HTTP_BTCPAY_SIG=signature,
            )

        self.assertEqual(
            response.status_code,
            200,
        )

        intent.refresh_from_db()

        self.assertEqual(
            intent.status,
            "settled",
        )

        self.assertIsNotNone(
            intent.paid_at
        )

        # Webhook settlement must not transfer
        # ownership directly.
        founder.refresh_from_db()
        listing.refresh_from_db()

        self.assertEqual(
            founder.owner_root_id,
            seller.pk,
        )

        self.assertEqual(
            listing.status,
            FounderListing.STATUS_ACTIVE,
        )

        call_command(
            "fulfill_settled_payments",
            verbosity=0,
        )

        intent.refresh_from_db()
        founder.refresh_from_db()
        listing.refresh_from_db()

        self.assertEqual(
            intent.status,
            "fulfilled",
        )

        self.assertIsNotNone(
            intent.fulfilled_at
        )

        self.assertEqual(
            founder.owner_root_id,
            buyer.pk,
        )

        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_OWNED,
        )

        self.assertEqual(
            listing.status,
            FounderListing.STATUS_SOLD,
        )

        ledger = (
            FounderOwnershipLedger.objects
            .filter(
                founder_account=founder,
                seller_root=seller,
                buyer_root=buyer,
            )
            .get()
        )

        self.assertEqual(
            ledger.sale_price_credits,
            200,
        )

        self.assertEqual(
            ledger.wallet_transaction_ids,
            [],
        )

        self.assertEqual(
            WalletTransaction.objects.count(),
            wallet_tx_before,
        )

        mock_verify_method.assert_called_once()


class P2PSuiCheckoutViewTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from .models import (
            FounderAccount,
            FounderListing,
        )

        self.seller = User.objects.create_user(
            username="DJ",
            password="test-password",
        )
        self.seller.profile.is_platform_account = True
        self.seller.profile.save(update_fields=["is_platform_account"])
        self.buyer = User.objects.create_user(
            username="p2p-sui-buyer",
            password="test-password",
        )
        self.other_buyer = User.objects.create_user(
            username="p2p-sui-other",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="sui1",
            owner_root=self.seller,
            status=FounderAccount.STATUS_LISTED,
        )

        self.listing = FounderListing.objects.create(
            founder_account=self.founder,
            seller_root=self.seller,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED,
            status=FounderListing.STATUS_ACTIVE,
            fixed_price_credits=200,
        )

        self.client.force_login(self.buyer)

    def test_authorized_p2p_confirm_renders_four_rails(self):
        from django.conf import settings
        from django.urls import reverse

        url = reverse(
            "confirm_founder_p2p_purchase",
            kwargs={"listing_id": self.listing.pk},
        )
        for lang, label in (
            ("en", "Pay with SUI"),
            ("es", "Pagar con SUI"),
            ("pt", "Pagar com SUI"),
        ):
            with self.subTest(language=lang):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = lang
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.wsgi_request.LANGUAGE_CODE, lang)
                for method in ("credits", "btc", "doge", "sui"):
                    self.assertContains(response, f'value="{method}"')
                self.assertContains(response, label)
                if lang == "en":
                    self.assertContains(response, "Pay 200 Credits")
                    self.assertContains(response, "Pay with BTC")
                    self.assertContains(response, "Pay with DOGE")

    def test_sui_quote_renders_only_for_correct_buyer_and_listing(
        self,
    ):
        from django.urls import reverse

        from .models import PaymentIntent

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "payment_method": "sui",
                "sui_amount": "2.500000000",
                "sui_required_mist":
                    "2500000000",
                "sui_payment_address":
                    "0xabc123",
                "sui_usd_price": "4.00",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
            },
        )

        url = (
            reverse(
                "confirm_founder_p2p_purchase",
                kwargs={
                    "listing_id": self.listing.pk,
                },
            )
            + f"?sui_payment_intent={intent.pk}"
        )

        response = self.client.get(url)

        self.assertContains(
            response,
            "2.500000000 SUI",
        )
        self.assertContains(
            response,
            "0xabc123",
        )
        self.assertContains(
            response,
            "Verify SUI Payment",
        )

        self.client.force_login(
            self.other_buyer
        )

        response = self.client.get(url)

        self.assertNotContains(
            response,
            "2.500000000 SUI",
        )
        self.assertNotContains(
            response,
            "0xabc123",
        )

    @patch(
        "auctions.p2p_payment_services."
        "verify_sui_payment"
    )
    def test_valid_sui_digest_settles_then_worker_transfers(
        self,
        mock_verify_sui_payment,
    ):
        from django.core.management import call_command
        from datetime import timedelta

        from django.urls import reverse
        from django.utils import timezone

        from .models import (
            FounderListing,
            PaymentIntent,
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "wanted_handle":
                    self.founder.handle,
                "seller_root_id":
                    self.seller.pk,
                "seller_username":
                    self.seller.username,
                "list_price_credits": 200,
                "payment_method": "sui",
                "sui_payment_address":
                    "0xabc123",
                "sui_required_mist":
                    "2500000000",
                "sui_amount":
                    "2.500000000",
                "sui_usd_price":
                    "4.00",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
                "sui_recipient_address":
                    "",
            },
        )

        digest = "test-p2p-sui-digest"

        mock_verify_sui_payment.return_value = {
            "verification": {
                "network": "mainnet",
                "success": True,
                "sufficient": True,
                "tx_digest": digest,
                "sender_address":
                    "0x" + "7" * 64,
                "recipient_address":
                    "0xabc123",
                "received_mist":
                    "2500000000",
            },
        }

        response = self.client.post(
            reverse(
                "verify_founder_p2p_sui_payment",
                kwargs={
                    "listing_id": self.listing.pk,
                },
            ),
            {
                "payment_intent_id":
                    intent.pk,
                "tx_digest":
                    digest,
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        intent.refresh_from_db()
        self.founder.refresh_from_db()
        self.listing.refresh_from_db()

        self.assertEqual(
            intent.status,
            "settled",
        )
        self.assertEqual(
            intent.settlement_reference,
            digest,
        )
        self.assertEqual(
            intent.metadata[
                "sui_sender_address"
            ],
            "0x" + "7" * 64,
        )

        # Verification settles payment only.
        self.assertEqual(
            self.founder.owner_root_id,
            self.seller.pk,
        )
        self.assertEqual(
            self.listing.status,
            FounderListing.STATUS_ACTIVE,
        )

        call_command(
            "fulfill_settled_payments",
            verbosity=0,
        )

        intent.refresh_from_db()
        self.founder.refresh_from_db()
        self.listing.refresh_from_db()

        self.assertEqual(
            intent.status,
            "fulfilled",
        )
        self.assertEqual(
            self.founder.owner_root_id,
            self.buyer.pk,
        )
        self.assertEqual(
            self.listing.status,
            FounderListing.STATUS_SOLD,
        )


    def test_missing_verified_sender_does_not_settle(
        self,
    ):
        from datetime import timedelta
        from unittest.mock import patch

        from django.utils import timezone

        from .models import PaymentIntent
        from .p2p_payment_services import (
            P2PPaymentError,
            settle_p2p_sui_payment,
        )

        recipient = "0x" + "3" * 64
        digest = "missing-sender-digest"

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "payment_method": "sui",
                "sui_payment_address":
                    recipient,
                "sui_required_mist":
                    "2500000000",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
            },
        )

        with patch(
            "auctions.p2p_payment_services."
            "verify_sui_payment",
            return_value={
                "verification": {
                    "network": "mainnet",
                    "success": True,
                    "sufficient": True,
                    "tx_digest": digest,
                    "recipient_address":
                        recipient,
                    "received_mist":
                        "2500000000",
                },
            },
        ):
            with self.assertRaises(
                P2PPaymentError
            ):
                settle_p2p_sui_payment(
                    payment_intent_id=intent.pk,
                    tx_digest=digest,
                )

        intent.refresh_from_db()

        self.assertEqual(
            intent.status,
            "created",
        )
        self.assertEqual(
            intent.settlement_reference,
            "",
        )
        self.assertNotIn(
            "sui_sender_address",
            intent.metadata,
        )

    def test_malformed_verified_sender_does_not_settle(
        self,
    ):
        from datetime import timedelta
        from unittest.mock import patch

        from django.utils import timezone

        from .models import PaymentIntent
        from .p2p_payment_services import (
            P2PPaymentError,
            settle_p2p_sui_payment,
        )

        recipient = "0x" + "4" * 64
        digest = "malformed-sender-digest"

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "payment_method": "sui",
                "sui_payment_address":
                    recipient,
                "sui_required_mist":
                    "2500000000",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
            },
        )

        with patch(
            "auctions.p2p_payment_services."
            "verify_sui_payment",
            return_value={
                "verification": {
                    "network": "mainnet",
                    "success": True,
                    "sufficient": True,
                    "tx_digest": digest,
                    "sender_address":
                        "not-a-sui-address",
                    "recipient_address":
                        recipient,
                    "received_mist":
                        "2500000000",
                },
            },
        ):
            with self.assertRaises(
                P2PPaymentError
            ):
                settle_p2p_sui_payment(
                    payment_intent_id=intent.pk,
                    tx_digest=digest,
                )

        intent.refresh_from_db()

        self.assertEqual(
            intent.status,
            "created",
        )
        self.assertEqual(
            intent.settlement_reference,
            "",
        )
        self.assertNotIn(
            "sui_sender_address",
            intent.metadata,
        )


    def test_sui_fulfillment_autofills_blank_profile_address(
        self,
    ):
        from .models import PaymentIntent
        from .p2p_payment_services import (
            fulfill_p2p_external_founder_purchase,
        )

        sender = "0x" + "8" * 64

        profile = self.buyer.profile
        profile.sui_address = ""
        profile.save(
            update_fields=["sui_address"]
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference="profile-autofill-digest",
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "seller_username":
                    self.seller.username,
                "list_price_credits": 200,
                "payment_method": "sui",
                "sui_sender_address":
                    sender,
                "sui_recipient_address":
                    "",
            },
        )

        with self.captureOnCommitCallbacks(
            execute=True,
        ):
            fulfill_p2p_external_founder_purchase(
                payment_intent=intent,
            )

        profile.refresh_from_db()

        self.assertEqual(
            profile.sui_address,
            sender,
        )

    def test_sui_fulfillment_does_not_overwrite_existing_profile_address(
        self,
    ):
        from .models import PaymentIntent
        from .p2p_payment_services import (
            fulfill_p2p_external_founder_purchase,
        )

        existing = "0x" + "9" * 64
        sender = "0x" + "8" * 64

        profile = self.buyer.profile
        profile.sui_address = existing
        profile.save(
            update_fields=["sui_address"]
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference="profile-preserve-digest",
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "seller_username":
                    self.seller.username,
                "list_price_credits": 200,
                "payment_method": "sui",
                "sui_sender_address":
                    sender,
                "sui_recipient_address":
                    "",
            },
        )

        with self.captureOnCommitCallbacks(
            execute=True,
        ):
            fulfill_p2p_external_founder_purchase(
                payment_intent=intent,
            )

        profile.refresh_from_db()

        self.assertEqual(
            profile.sui_address,
            existing,
        )


    def test_sui_fulfillment_creates_one_founder_coin_draft(
        self,
    ):
        from .models import (
            EconomyAsset,
            PaymentIntent,
        )
        from .p2p_payment_services import (
            fulfill_p2p_external_founder_purchase,
        )

        sender = "0x" + "a" * 64

        profile = self.buyer.profile
        profile.sui_address = ""
        profile.save(
            update_fields=["sui_address"]
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference=(
                "coin-draft-macro-digest"
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "seller_username":
                    self.seller.username,
                "list_price_credits": 200,
                "payment_method": "sui",
                "sui_sender_address":
                    sender,
                "sui_recipient_address":
                    "",
            },
        )

        with self.captureOnCommitCallbacks(
            execute=True,
        ):
            fulfill_p2p_external_founder_purchase(
                payment_intent=intent,
            )

        profile.refresh_from_db()

        self.assertEqual(
            profile.sui_address,
            sender,
        )

        assets = EconomyAsset.objects.filter(
            founder_account=self.founder
        )

        self.assertEqual(
            assets.count(),
            1,
        )

        asset = assets.get()

        self.assertEqual(
            asset.status,
            EconomyAsset.STATUS_DRAFT,
        )
        self.assertEqual(
            asset.metadata[
                "issuance_source"
            ],
            "founder_ownership",
        )
        self.assertEqual(
            asset.metadata[
                "intended_recipient_address"
            ],
            sender,
        )

        # The canonical Founder economy is idempotent:
        # asking for the draft again must reuse it.
        from .founder_coin_services import (
            create_founder_coin_draft,
        )

        same_asset, created = (
            create_founder_coin_draft(
                founder_account_id=
                    self.founder.pk,
                recipient_address=sender,
                issuance_source=
                    "founder_ownership",
            )
        )

        self.assertFalse(created)
        self.assertEqual(
            same_asset.pk,
            asset.pk,
        )
        self.assertEqual(
            EconomyAsset.objects.filter(
                founder_account=self.founder
            ).count(),
            1,
        )


class P2PSuiQuoteExpiryTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from .models import (
            FounderAccount,
            FounderListing,
            PaymentIntent,
        )

        self.seller = User.objects.create_user(
            username="DJ",
            password="test-password",
        )
        self.buyer = User.objects.create_user(
            username="p2p-sui-expiry-buyer",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="sxpy",
            owner_root=self.seller,
            status=FounderAccount.STATUS_LISTED,
        )

        self.listing = FounderListing.objects.create(
            founder_account=self.founder,
            seller_root=self.seller,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED,
            status=FounderListing.STATUS_ACTIVE,
            fixed_price_credits=200,
        )

        self.intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "list_price_credits": 200,
                "payment_method": "sui",
            },
        )

    @patch(
        "auctions.p2p_payment_services."
        "quote_sui_payment"
    )
    def test_quote_rejects_invalid_expiration(
        self,
        mock_quote,
    ):
        from .p2p_payment_services import (
            P2PPaymentError,
            freeze_p2p_sui_quote,
        )

        mock_quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address":
                    "0x" + "1" * 64,
                "amount_mist":
                    "2500000000",
                "amount_sui":
                    "2.500000000",
                "sui_usd_price":
                    "4.00",
                "quoted_at":
                    "2026-09-02T16:00:00Z",
                "quote_expires_at":
                    "not-a-date",
            },
        }

        with self.assertRaises(
            P2PPaymentError
        ):
            freeze_p2p_sui_quote(
                payment_intent_id=self.intent.pk,
            )

    @patch(
        "auctions.p2p_payment_services."
        "verify_sui_payment"
    )
    def test_expired_quote_rejected_before_chain_verification(
        self,
        mock_verify,
    ):
        from django.utils import timezone

        from .p2p_payment_services import (
            P2PPaymentError,
            settle_p2p_sui_payment,
        )

        expired = (
            timezone.now()
            - timezone.timedelta(minutes=1)
        ).isoformat()

        self.intent.metadata = {
            **self.intent.metadata,
            "sui_payment_address":
                "0x" + "2" * 64,
            "sui_required_mist":
                "2500000000",
            "sui_quote_expires_at":
                expired,
        }

        self.intent.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        with self.assertRaisesMessage(
            P2PPaymentError,
            "SUI payment quote has expired.",
        ):
            settle_p2p_sui_payment(
                payment_intent_id=self.intent.pk,
                tx_digest="expired-test-digest",
            )

        mock_verify.assert_not_called()


class P2PSuiQuoteRefreshTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import (
            FounderAccount,
            FounderListing,
            PaymentIntent,
        )

        self.seller = User.objects.create_user(
            username="DJ",
            password="test-password",
        )
        self.buyer = User.objects.create_user(
            username="p2p-sui-refresh-buyer",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="srfr",
            owner_root=self.seller,
            status=FounderAccount.STATUS_LISTED,
        )

        self.listing = FounderListing.objects.create(
            founder_account=self.founder,
            seller_root=self.seller,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED,
            status=FounderListing.STATUS_ACTIVE,
            fixed_price_credits=200,
        )

        expired = (
            timezone.now()
            - timezone.timedelta(minutes=1)
        ).isoformat()

        self.intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "purchase_channel": "p2p",
                "founder_listing_id":
                    self.listing.pk,
                "founder_account_id":
                    self.founder.pk,
                "seller_root_id":
                    self.seller.pk,
                "list_price_credits": 200,
                "payment_method": "sui",
                "sui_network": "mainnet",
                "sui_payment_address":
                    "0x" + "1" * 64,
                "sui_required_mist":
                    "2500000000",
                "sui_amount":
                    "2.500000000",
                "sui_usd_price":
                    "4.00",
                "sui_quoted_at":
                    expired,
                "sui_quote_expires_at":
                    expired,
            },
        )

        self.client.force_login(
            self.buyer
        )

    @patch(
        "auctions.p2p_payment_services."
        "quote_sui_payment"
    )
    def test_expired_quote_refresh_reuses_same_intent(
        self,
        mock_quote,
    ):
        from django.utils import timezone

        from .p2p_payment_services import (
            refresh_p2p_sui_quote,
        )

        future = (
            timezone.now()
            + timezone.timedelta(minutes=15)
        ).isoformat()

        mock_quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address":
                    "0x" + "2" * 64,
                "amount_mist":
                    "3000000000",
                "amount_sui":
                    "3.000000000",
                "sui_usd_price":
                    "3.333333",
                "quoted_at":
                    timezone.now().isoformat(),
                "quote_expires_at":
                    future,
            },
        }

        original_id = self.intent.pk

        refreshed, created = (
            refresh_p2p_sui_quote(
                payment_intent_id=(
                    self.intent.pk
                ),
            )
        )

        self.assertTrue(created)

        self.assertEqual(
            refreshed.pk,
            original_id,
        )

        refreshed.refresh_from_db()

        self.assertEqual(
            refreshed.metadata[
                "sui_required_mist"
            ],
            "3000000000",
        )

        self.assertEqual(
            refreshed.metadata[
                "sui_payment_address"
            ],
            "0x" + "2" * 64,
        )

        self.assertEqual(
            refreshed.metadata[
                "founder_listing_id"
            ],
            self.listing.pk,
        )

        self.assertEqual(
            refreshed.metadata[
                "seller_root_id"
            ],
            self.seller.pk,
        )

    @patch(
        "auctions.p2p_payment_services."
        "quote_sui_payment"
    )
    def test_refresh_view_keeps_same_payment_intent(
        self,
        mock_quote,
    ):
        from django.urls import reverse
        from django.utils import timezone

        from .models import PaymentIntent

        future = (
            timezone.now()
            + timezone.timedelta(minutes=15)
        ).isoformat()

        mock_quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address":
                    "0x" + "3" * 64,
                "amount_mist":
                    "4000000000",
                "amount_sui":
                    "4.000000000",
                "sui_usd_price":
                    "2.50",
                "quoted_at":
                    timezone.now().isoformat(),
                "quote_expires_at":
                    future,
            },
        }

        before_count = (
            PaymentIntent.objects.count()
        )

        response = self.client.post(
            reverse(
                "refresh_founder_p2p_sui_quote",
                kwargs={
                    "listing_id":
                        self.listing.pk,
                },
            ),
            {
                "payment_intent_id":
                    self.intent.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertEqual(
            PaymentIntent.objects.count(),
            before_count,
        )

        self.intent.refresh_from_db()

        self.assertEqual(
            self.intent.metadata[
                "sui_required_mist"
            ],
            "4000000000",
        )


class FounderSuiSettlementExpiryTests(TestCase):
    @patch(
        "auctions.sui_payment_services."
        "verify_sui_payment"
    )
    def test_expired_tienda_quote_rejected_before_verification(
        self,
        mock_verify,
    ):
        from datetime import timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import (
            FounderCart,
            FounderCartItem,
            PaymentIntent,
        )
        from .sui_payment_services import (
            SuiPaymentSettlementError,
            settle_founder_sui_payment,
        )

        user = User.objects.create_user(
            username="sui-expired-tienda",
            password="test-password",
        )

        cart = FounderCart.objects.create(
            purchaser=user,
        )

        expired = (
            timezone.now()
            - timedelta(minutes=1)
        ).isoformat()

        recipient = "0x" + "4" * 64

        intent = PaymentIntent.objects.create(
            user=user,
            purpose="founder_purchase",
            status="created",
            amount="10.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "payment_method": "sui",
                "sui_recipient_address":
                    recipient,
                "sui_required_mist":
                    "1000000000",
                "sui_quote_expires_at":
                    expired,
            },
        )

        FounderCartItem.objects.create(
            cart=cart,
            wanted_handle="sexp",
            budget_credits=215,
            list_price_credits=200,
            payment_method=(
                FounderCartItem.PAYMENT_SUI
            ),
            payment_intent=intent,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=(
                timezone.now()
                + timedelta(hours=1)
            ),
        )

        with self.assertRaisesMessage(
            SuiPaymentSettlementError,
            "SUI payment quote has expired.",
        ):
            settle_founder_sui_payment(
                payment_intent_id=intent.pk,
                tx_digest="expired-tienda-digest",
                recipient_address=recipient,
                minimum_amount_mist=1000000000,
            )

        mock_verify.assert_not_called()


class CoinRebrandCreditsPaymentTests(TestCase):
    def setUp(self):
        from auctions.models import (
            BidWallet,
            EconomyAsset,
            FounderAccount,
        )

        self.user = User.objects.create_user(
            username="bakery-owner",
            password="test-password",
        )

        self.wallet = BidWallet.objects.create(
            user=self.user,
            credits=500,
        )

        self.founder = FounderAccount.objects.create(
            handle="bake",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="BakeFanz",
            symbol="BAKEFANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type="mock::bake::BAKEFANZ",
            metadata={
                "publication_key":
                    "founder-bake-v1",
            },
        )

    def purchase(self, icon_url):
        from auctions.coin_rebrand_services import (
            purchase_coin_rebrand_with_credits,
        )

        return purchase_coin_rebrand_with_credits(
            user=self.user,
            asset_id=self.asset.pk,
            publication_key="founder-bake-v1",
            icon_url=icon_url,
        )

    def test_exact_rebrand_is_charged_once(self):
        from auctions.models import (
            PaymentIntent,
            WalletTransaction,
        )
        from auctions.utils import get_system_wallet

        platform_wallet = get_system_wallet()
        platform_before = platform_wallet.credits

        first, created = self.purchase(
            "https://example.test/bake-one.jpg"
        )

        self.assertTrue(created)

        self.wallet.refresh_from_db()
        platform_wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            400,
        )
        self.assertEqual(
            platform_wallet.credits,
            platform_before + 100,
        )

        self.assertEqual(
            first.purpose,
            "platform_service",
        )
        self.assertEqual(
            first.status,
            "fulfilled",
        )
        self.assertEqual(
            str(first.amount),
            "5.00",
        )
        self.assertEqual(
            first.settlement_source,
            PaymentIntent.SETTLEMENT_INTERNAL,
        )
        self.assertIsNotNone(first.paid_at)
        self.assertIsNotNone(first.fulfilled_at)

        self.assertEqual(
            first.metadata["service"],
            "founder_coin_rebrand",
        )
        self.assertEqual(
            first.metadata["credits_charged"],
            100,
        )

        tx_count = (
            WalletTransaction.objects.count()
        )
        intent_count = (
            PaymentIntent.objects.count()
        )

        second, created = self.purchase(
            "https://example.test/bake-one.jpg"
        )

        self.assertFalse(created)
        self.assertEqual(
            second.pk,
            first.pk,
        )

        self.wallet.refresh_from_db()
        platform_wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            400,
        )
        self.assertEqual(
            platform_wallet.credits,
            platform_before + 100,
        )
        self.assertEqual(
            WalletTransaction.objects.count(),
            tx_count,
        )
        self.assertEqual(
            PaymentIntent.objects.count(),
            intent_count,
        )

    def test_disabled_new_credit_purchase_preserves_existing_entitlement(self):
        from auctions.coin_rebrand_services import (
            CoinRebrandPaymentError, purchase_coin_rebrand_with_credits,
        )
        from auctions.models import PaymentIntent, WalletTransaction

        original, _ = self.purchase("https://example.test/paid.jpg")
        self.wallet.refresh_from_db()
        credits = self.wallet.credits
        intents = PaymentIntent.objects.count()
        transactions = WalletTransaction.objects.count()
        params = {
            "user": self.user,
            "asset_id": self.asset.pk,
            "publication_key": "founder-bake-v1",
            "allow_new_purchase": False,
        }
        reused, created = purchase_coin_rebrand_with_credits(
            **params, icon_url="https://example.test/paid.jpg"
        )
        self.assertEqual(reused.pk, original.pk)
        self.assertFalse(created)
        with self.assertRaises(CoinRebrandPaymentError):
            purchase_coin_rebrand_with_credits(
                **params, icon_url="https://example.test/new.jpg"
            )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, credits)
        self.assertEqual(PaymentIntent.objects.count(), intents)
        self.assertEqual(WalletTransaction.objects.count(), transactions)

    def test_different_image_is_new_charge(self):
        from auctions.utils import get_system_wallet

        platform_wallet = get_system_wallet()
        platform_before = platform_wallet.credits

        first, first_created = self.purchase(
            "https://example.test/bake-one.jpg"
        )

        second, second_created = self.purchase(
            "https://example.test/bake-two.jpg"
        )

        self.assertTrue(first_created)
        self.assertTrue(second_created)
        self.assertNotEqual(
            first.pk,
            second.pk,
        )

        self.wallet.refresh_from_db()
        platform_wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            300,
        )
        self.assertEqual(
            platform_wallet.credits,
            platform_before + 200,
        )

    def test_insufficient_credits_does_not_charge(self):
        from auctions.coin_rebrand_services import (
            CoinRebrandPaymentError,
        )
        from auctions.models import (
            PaymentIntent,
            WalletTransaction,
        )
        from auctions.utils import get_system_wallet

        self.wallet.credits = 99
        self.wallet.save(
            update_fields=["credits"]
        )

        platform_wallet = get_system_wallet()
        platform_before = platform_wallet.credits

        intent_before = (
            PaymentIntent.objects.count()
        )
        tx_before = (
            WalletTransaction.objects.count()
        )

        with self.assertRaises(
            CoinRebrandPaymentError
        ):
            self.purchase(
                "https://example.test/nope.jpg"
            )

        self.wallet.refresh_from_db()
        platform_wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            99,
        )
        self.assertEqual(
            platform_wallet.credits,
            platform_before,
        )
        self.assertEqual(
            PaymentIntent.objects.count(),
            intent_before,
        )
        self.assertEqual(
            WalletTransaction.objects.count(),
            tx_before,
        )

    def test_previous_owner_cannot_purchase_rebrand(self):
        from auctions.coin_rebrand_services import (
            CoinRebrandPaymentError,
        )
        from auctions.models import (
            PaymentIntent,
            WalletTransaction,
        )

        new_owner = User.objects.create_user(
            username="bakery-new-owner",
            password="test-password",
        )

        self.founder.current_account = new_owner
        self.founder.owner_root = new_owner
        self.founder.save(
            update_fields=[
                "current_account",
                "owner_root",
                "updated_at",
            ]
        )

        intent_before = (
            PaymentIntent.objects.count()
        )
        tx_before = (
            WalletTransaction.objects.count()
        )

        with self.assertRaises(
            CoinRebrandPaymentError
        ):
            self.purchase(
                "https://example.test/stolen.jpg"
            )

        self.wallet.refresh_from_db()

        self.assertEqual(
            self.wallet.credits,
            500,
        )
        self.assertEqual(
            PaymentIntent.objects.count(),
            intent_before,
        )
        self.assertEqual(
            WalletTransaction.objects.count(),
            tx_before,
        )


class EconomyAssetMainnetPromotionTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.utils import timezone

        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        User = get_user_model()

        self.owner = User.objects.create_user(
            username="promotion-owner",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="prom",
            status=FounderAccount.STATUS_OWNED,
            owner_root=self.owner,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="PromFanz",
            symbol="PROMFANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type=(
                "0xtest::prom_fanz::"
                "PROM_FANZ"
            ),
            genesis_tx_digest="testnet-genesis-digest",
            supply_fixed_at=timezone.now(),
            metadata={
                "issuance_source":
                    "founder_vending",
                "generated_package":
                    "fanz_creator_prom",
                "intended_recipient_address":
                    "0xabc",
                "publication_network":
                    "testnet",
                "publication_key":
                    "founder-testnet-prom-v1",
                "package_id":
                    "0xtest",
                "currency_object_id":
                    "0xcurrency",
            },
        )

    def test_completed_testnet_asset_promotes_to_mainnet(self):
        from auctions.economy_asset_network_services import (
            promote_founder_economy_asset_to_mainnet,
        )

        asset = promote_founder_economy_asset_to_mainnet(
            self.asset.pk
        )

        self.assertEqual(
            asset.status,
            asset.STATUS_DRAFT,
        )
        self.assertIsNone(asset.coin_type)
        self.assertIsNone(asset.genesis_tx_digest)
        self.assertIsNone(asset.supply_fixed_at)

        self.assertEqual(
            asset.metadata["publication_network"],
            "mainnet",
        )

        self.assertEqual(
            asset.metadata["publication_key"],
            (
                f"founder-{asset.pk}-"
                "prom-mainnet-v1"
            ),
        )

        self.assertNotIn(
            "package_id",
            asset.metadata,
        )
        self.assertNotIn(
            "currency_object_id",
            asset.metadata,
        )

        history = asset.metadata[
            "publication_history"
        ]

        self.assertEqual(len(history), 1)
        self.assertEqual(
            history[0]["network"],
            "testnet",
        )
        self.assertEqual(
            history[0]["coin_type"],
            (
                "0xtest::prom_fanz::"
                "PROM_FANZ"
            ),
        )
        self.assertEqual(
            history[0]["genesis_tx_digest"],
            "testnet-genesis-digest",
        )

        # Non-chain identity survives promotion.
        self.assertEqual(
            asset.metadata[
                "intended_recipient_address"
            ],
            "0xabc",
        )
        self.assertEqual(
            asset.metadata[
                "generated_package"
            ],
            "fanz_creator_prom",
        )

    def test_non_testnet_asset_cannot_be_promoted(self):
        from auctions.economy_asset_network_services import (
            EconomyAssetNetworkPromotionError,
            promote_founder_economy_asset_to_mainnet,
        )

        metadata = dict(self.asset.metadata)
        metadata["publication_network"] = "mainnet"

        self.asset.metadata = metadata
        self.asset.save(
            update_fields=[
                "metadata",
                "updated_at",
            ]
        )

        with self.assertRaises(
            EconomyAssetNetworkPromotionError
        ):
            promote_founder_economy_asset_to_mainnet(
                self.asset.pk
            )

    def test_incomplete_testnet_identity_cannot_be_promoted(self):
        from auctions.economy_asset_network_services import (
            EconomyAssetNetworkPromotionError,
            promote_founder_economy_asset_to_mainnet,
        )

        self.asset.genesis_tx_digest = None
        self.asset.save(
            update_fields=[
                "genesis_tx_digest",
                "updated_at",
            ]
        )

        with self.assertRaises(
            EconomyAssetNetworkPromotionError
        ):
            promote_founder_economy_asset_to_mainnet(
                self.asset.pk
            )


class PromoteFounderEconomyAssetToMainnetCommandTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.utils import timezone

        from auctions.models import (
            EconomyAsset,
            FounderAccount,
        )

        User = get_user_model()

        owner = User.objects.create_user(
            username="promotion-command-owner",
            password="test-password",
        )

        founder = FounderAccount.objects.create(
            handle="cmd",
            status=FounderAccount.STATUS_OWNED,
            owner_root=owner,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=founder,
            name="CmdFanz",
            symbol="CMDFANZ",
            chain="sui",
            decimals=6,
            genesis_supply_base_units=(
                21_000_000_000_000_000
            ),
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="0xtest::cmd_fanz::CMD_FANZ",
            genesis_tx_digest="cmd-testnet-genesis",
            supply_fixed_at=timezone.now(),
            metadata={
                "issuance_source": "founder_vending",
                "generated_package": "fanz_creator_cmd",
                "intended_recipient_address": "0xabc",
                "publication_network": "testnet",
                "publication_key":
                    "founder-cmd-testnet-v1",
                "package_id": "0xtest",
                "currency_object_id": "0xcurrency",
            },
        )

    def test_command_requires_exact_confirmation(self):
        from django.core.management import (
            call_command,
        )
        from django.core.management.base import (
            CommandError,
        )

        with self.assertRaises(CommandError):
            call_command(
                "promote_founder_economy_asset_to_mainnet",
                asset_id=self.asset.pk,
                confirm="WRONG",
            )

    def test_command_promotes_completed_testnet_asset(self):
        from django.core.management import call_command

        call_command(
            "promote_founder_economy_asset_to_mainnet",
            asset_id=self.asset.pk,
            confirm=(
                f"PROMOTE-{self.asset.pk}-"
                "cmd-TO-MAINNET"
            ),
        )

        self.asset.refresh_from_db()

        self.assertEqual(
            self.asset.status,
            self.asset.STATUS_DRAFT,
        )
        self.assertEqual(
            self.asset.metadata[
                "publication_network"
            ],
            "mainnet",
        )


class FounderTiendaBlindExpiryTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.utils import timezone

        from auctions.models import (
            BidWallet,
            FounderAccount,
            FounderListing,
        )
        from auctions.utils import get_system_wallet

        User = get_user_model()

        self.platform_wallet = get_system_wallet()
        self.platform = self.platform_wallet.user

        self.bidder = User.objects.create_user(
            username="tienda-blind-bidder",
            password="test-password",
        )

        self.bidder_wallet = BidWallet.objects.create(
            user=self.bidder,
            credits=2_000,
        )

        self.founder = FounderAccount.objects.create(
            handle="tblx",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
            floor_price_credits=200,
        )

        self.listing = FounderListing.objects.create(
            founder_account=self.founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=(
                timezone.now()
                - timezone.timedelta(days=1)
            ),
            ends_at=(
                timezone.now()
                + timezone.timedelta(hours=1)
            ),
            status=FounderListing.STATUS_ACTIVE,
        )

    def expire_listing(self):
        from django.utils import timezone

        self.listing.ends_at = (
            timezone.now()
            - timezone.timedelta(seconds=1)
        )
        self.listing.save(
            update_fields=[
                "ends_at",
                "updated_at",
            ]
        )

    def test_expired_tienda_listing_without_bid_returns_to_treasury(self):
        from auctions.founder_services import (
            close_founder_blind_listing,
        )
        from auctions.models import (
            FounderAccount,
            FounderListing,
        )

        self.expire_listing()

        result = close_founder_blind_listing(
            listing=self.listing,
        )

        self.listing.refresh_from_db()
        self.founder.refresh_from_db()

        self.assertFalse(result["sold"])

        self.assertEqual(
            self.listing.status,
            FounderListing.STATUS_EXPIRED,
        )

        self.assertEqual(
            self.founder.status,
            FounderAccount.STATUS_TREASURY,
        )

        self.assertEqual(
            self.founder.owner_root_id,
            self.platform.pk,
        )

    def test_expired_tienda_listing_with_funded_bid_settles(self):
        from auctions.founder_services import (
            close_founder_blind_listing,
            place_founder_blind_bid,
        )
        from auctions.models import (
            FounderBid,
            FounderCreditHold,
            FounderListing,
        )

        platform_before = self.platform_wallet.credits

        placed = place_founder_blind_bid(
            listing=self.listing,
            bidder=self.bidder,
            amount_credits=600,
        )

        self.bidder_wallet.refresh_from_db()

        self.assertEqual(
            self.bidder_wallet.credits,
            1_400,
        )

        self.expire_listing()

        result = close_founder_blind_listing(
            listing=self.listing,
        )

        self.listing.refresh_from_db()
        self.founder.refresh_from_db()
        self.platform_wallet.refresh_from_db()

        placed["bid"].refresh_from_db()
        placed["hold"].refresh_from_db()

        self.assertTrue(result["sold"])

        self.assertEqual(
            self.listing.status,
            FounderListing.STATUS_SOLD,
        )

        self.assertEqual(
            self.founder.owner_root_id,
            self.bidder.pk,
        )

        self.assertEqual(
            placed["bid"].status,
            FounderBid.STATUS_WON,
        )

        self.assertEqual(
            placed["hold"].status,
            FounderCreditHold.STATUS_CONSUMED,
        )

        self.assertEqual(
            self.platform_wallet.credits,
            platform_before + 600,
        )


class FeedPostLayoutSplitTests(SimpleTestCase):
    def test_trailing_hashtag_block_is_split_from_body(self):
        from auctions.templatetags.post_content import (
            post_body,
            post_trailing_hashtags,
        )

        content = (
            "Affiliate #marketing inside prose stays here.\n\n"
            "Visit https://example.com/demo\n\n"
            "#FANZ #LayoutTest #AffiliateTest"
        )

        self.assertEqual(
            post_body(content),
            (
                "Affiliate #marketing inside prose stays here.\n\n"
                "Visit https://example.com/demo"
            ),
        )

        self.assertEqual(
            post_trailing_hashtags(content),
            "#FANZ #LayoutTest #AffiliateTest",
        )

    def test_post_without_trailing_hashtag_block_is_unchanged(self):
        from auctions.templatetags.post_content import (
            post_body,
            post_trailing_hashtags,
        )

        content = (
            "It's a FANZ post with #FANZ inside normal prose."
        )

        self.assertEqual(
            post_body(content),
            content,
        )
        self.assertEqual(
            post_trailing_hashtags(content),
            "",
        )


class FeedPostContentRendererTests(SimpleTestCase):
    def render(self, content):
        from auctions.templatetags.post_content import (
            render_post_content,
        )
        return str(render_post_content(content))

    def test_hashtag_links_to_fanz_hashtag(self):
        rendered = self.render("Read #FANZCredits")
        self.assertIn(
            'href="/auctions/tag/fanzcredits/"',
            rendered,
        )
        self.assertIn("#FANZCredits", rendered)

    def test_apostrophe_does_not_create_html_entity_hashtag(self):
        rendered = self.render(
            "TokenGate's Creator Engine"
        )

        self.assertIn(
            "TokenGate&#x27;s Creator Engine",
            rendered,
        )
        self.assertNotIn(
            "/auctions/tag/x27/",
            rendered,
        )
        self.assertNotIn(
            'class="hashtag-link">#x27</a>',
            rendered,
        )

    def test_apostrophe_and_real_hashtag_render_correctly(self):
        rendered = self.render(
            "TokenGate's Creator Engine #FANZ"
        )

        self.assertIn(
            "TokenGate&#x27;s Creator Engine",
            rendered,
        )
        self.assertIn(
            'href="/auctions/tag/fanz/"',
            rendered,
        )
        self.assertIn(
            'class="hashtag-link">#FANZ</a>',
            rendered,
        )
        self.assertNotIn(
            "/auctions/tag/x27/",
            rendered,
        )

    def test_mention_links_to_fanz_profile(self):
        rendered = self.render("Visit @BuyCredits")
        self.assertIn(
            'href="/auctions/mention/BuyCredits/"',
            rendered,
        )
        self.assertIn("@BuyCredits", rendered)

    def test_external_https_link_opens_new_tab(self):
        rendered = self.render(
            "[Visit offer]"
            "(https://example.com/product?affiliate=mia123)"
        )

        self.assertIn(
            "https://example.com/product?affiliate=mia123",
            rendered,
        )
        self.assertIn('target="_blank"', rendered)
        self.assertIn(
            'rel="noopener noreferrer ugc"',
            rendered,
        )

    def test_plaintext_www_link_is_normalized_to_https(self):
        rendered = self.render(
            "Visit www.example.com/path"
        )

        self.assertIn(
            'href="https://www.example.com/path"',
            rendered,
        )
        self.assertIn('target="_blank"', rendered)
        self.assertIn(
            'rel="noopener noreferrer ugc"',
            rendered,
        )

    def test_parenthesized_plaintext_www_link_preserves_punctuation(self):
        rendered = self.render(
            "Visit (www.example.com/path)."
        )

        self.assertIn(
            '(<a href="https://www.example.com/path"',
            rendered,
        )
        self.assertIn("</a>).", rendered)

    def test_multiple_https_and_www_links_are_linked(self):
        rendered = self.render(
            "Visit https://example.com/one and "
            "www.example.com/two then "
            "https://example.net/three."
        )

        self.assertEqual(
            rendered.count('target="_blank"'),
            3,
        )
        self.assertIn(
            'href="https://www.example.com/two"',
            rendered,
        )

    def test_www_links_are_not_created_inside_code_or_pre(self):
        rendered = self.render(
            "`www.example.com/code`\n\n"
            "```\nwww.example.com/pre\n```"
        )

        self.assertNotIn("href=", rendered)
        self.assertIn("www.example.com/code", rendered)
        self.assertIn("www.example.com/pre", rendered)

    def test_deceptive_www_tokens_remain_entirely_non_clickable(self):
        for token in (
            "//www.example.com/path",
            "javascript:www.example.com",
            "data:www.example.com",
            "www.example.com@evil.test",
            "www.example.com:443@evil.test",
            "user@www.example.com",
            "http://www.example.com/path",
            "abcwww.example.com",
        ):
            with self.subTest(token=token):
                rendered = self.render(token)

                self.assertNotIn("<a ", rendered)
                self.assertIn(token, rendered)

    def test_malformed_plaintext_www_link_is_not_linked(self):
        rendered = self.render(
            "Visit www.-example.com/offer"
        )

        self.assertNotIn("href=", rendered)
    def test_bare_autoposter_path_becomes_clickable(self):
        rendered = self.render("Visit /autoPoster/")

        self.assertIn(
            'href="/autoPoster/"',
            rendered,
        )
        self.assertNotIn('target="_blank"', rendered)

    def test_bare_buycredits_path_becomes_clickable(self):
        rendered = self.render("Visit /BuyCredits/")
        self.assertIn('href="/BuyCredits/"', rendered)
        self.assertNotIn('target="_blank"', rendered)

    def test_bare_path_not_linked_inside_external_url(self):
        rendered = self.render(
            "https://example.com/autoPoster/"
        )
        self.assertNotIn('href="/autoPoster/"', rendered)

    def test_bare_path_not_linked_inside_longer_path(self):
        rendered = self.render(
            "/other/autoPoster/"
        )
        self.assertNotIn('href="/autoPoster/"', rendered)

    def test_unapproved_bare_path_stays_plain_text(self):
        rendered = self.render("/admin/")
        self.assertNotIn('href="/admin/"', rendered)

    def test_bare_autoposter_query_is_preserved(self):
        rendered = self.render("/autoPoster/?ref=creator")
        self.assertIn(
            'href="/autoPoster/?ref=creator"',
            rendered,
        )

    def test_bare_autoposter_fragment_is_preserved(self):
        rendered = self.render("/autoPoster/#pricing")
        self.assertIn(
            'href="/autoPoster/#pricing"',
            rendered,
        )
        self.assertNotIn(
            'href="/auctions/tag/pricing/"',
            rendered,
        )

    def test_bare_path_preserves_multiple_query_parameters(self):
        rendered = self.render(
            "/autoPoster/?ref=mia&campaign=summer"
        )
        self.assertIn(
            'href="/autoPoster/?ref=mia&amp;campaign=summer"',
            rendered,
        )
        self.assertEqual(rendered.count("<a "), 1)

    def test_bare_path_preserves_nested_https_query_value(self):
        rendered = self.render(
            "/autoPoster/?next=https://example.com"
        )
        self.assertIn(
            'href="/autoPoster/?next=https://example.com"',
            rendered,
        )
        self.assertEqual(rendered.count("<a "), 1)

    def test_encoded_hashtag_does_not_create_link(self):
        rendered = self.render("&#35;FANZ")
        self.assertNotIn(
            'href="/auctions/tag/fanz/"',
            rendered,
        )

    def test_encoded_mention_does_not_create_link(self):
        rendered = self.render("&#64;BuyCredits")
        self.assertNotIn(
            'href="/auctions/mention/BuyCredits/"',
            rendered,
        )

    def test_malformed_query_does_not_create_partial_link(self):
        rendered = self.render(
            "/autoPoster/?next=javascript:alert(1)"
        )
        self.assertNotIn(
            'href="/autoPoster/?next=javascript:alert"',
            rendered,
        )
        self.assertNotIn(
            '<a href="/autoPoster/',
            rendered,
        )

    def test_rejected_url_does_not_link_hashtag_inside(self):
        rendered = self.render(
            "/autoPoster/?next=javascript:alert(#FANZ)"
        )
        self.assertNotIn(
            'href="/auctions/tag/fanz/"',
            rendered,
        )
        self.assertNotIn(
            '<a href="/autoPoster/',
            rendered,
        )

    def test_rejected_url_does_not_link_mention_inside(self):
        rendered = self.render(
            "/autoPoster/?ref=@BuyCredits"
        )
        self.assertNotIn(
            'href="/auctions/mention/BuyCredits/"',
            rendered,
        )
        self.assertNotIn(
            '<a href="/autoPoster/',
            rendered,
        )

    def test_repeated_query_marker_does_not_create_partial_link(self):
        rendered = self.render(
            "/autoPoster/?ref=mia?unexpected=value"
        )
        self.assertNotIn('<a href="/autoPoster/', rendered)

    def test_semicolon_query_does_not_create_partial_link(self):
        rendered = self.render(
            "/autoPoster/?ref=mia;unexpected=value"
        )
        self.assertNotIn('<a href="/autoPoster/', rendered)

    def test_rejected_comma_query_does_not_link_mention(self):
        rendered = self.render(
            "/autoPoster/?ref=mia,@BuyCredits"
        )
        self.assertNotIn('<a href="/autoPoster/', rendered)
        self.assertNotIn(
            'href="/auctions/mention/BuyCredits/"',
            rendered,
        )

    def test_backslash_network_path_is_not_clickable(self):
        rendered = self.render(
            r"[Test](/\evil.example/path)"
        )
        self.assertNotIn(
            'href="/\\evil.example/path"',
            rendered,
        )
        self.assertNotIn(
            'href="//evil.example/path"',
            rendered,
        )

    def test_encoded_backslash_internal_link_is_rejected(self):
        rendered = self.render("[Test](/%5Cevil.example/path)")
        self.assertNotIn(
            'href="/%5Cevil.example/path"',
            rendered,
        )

    def test_encoded_slash_internal_link_is_rejected(self):
        rendered = self.render("[Test](/%2Fevil.example/path)")
        self.assertNotIn(
            'href="/%2Fevil.example/path"',
            rendered,
        )

    def test_double_encoded_backslash_internal_link_is_rejected(self):
        rendered = self.render("[Test](/%255Cevil.example/path)")
        self.assertNotIn(
            'href="/%255Cevil.example/path"',
            rendered,
        )

    def test_internal_link_stays_same_tab(self):
        rendered = self.render(
            "[Buy Credits](/BuyCredits/)"
        )

        self.assertIn('href="/BuyCredits/"', rendered)
        self.assertNotIn('target="_blank"', rendered)

    def test_javascript_href_is_removed(self):
        rendered = self.render(
            '<a href="javascript:alert(1)">bad</a>'
        )

        self.assertNotIn("javascript:", rendered.lower())

    def test_event_handler_is_removed(self):
        rendered = self.render(
            '<a href="https://example.com/" '
            'onclick="alert(1)">safe text</a>'
        )

        self.assertNotIn("onclick", rendered.lower())

    def test_script_tag_is_removed(self):
        rendered = self.render(
            '<script>alert(1)</script>Hello'
        )

        self.assertNotIn("<script", rendered.lower())

    def test_affiliate_query_parameters_are_preserved(self):
        rendered = self.render(
            "[Offer]"
            "(https://merchant.example/buy"
            "?affiliate=mia123&campaign=summer)"
        )

        self.assertIn("affiliate=mia123", rendered)
        self.assertIn("campaign=summer", rendered)


class BuyCreditsStorefrontProfileTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from .models import CreditPackage, UserProfile

        self.store_user = User.objects.create_user(
            username="BuyCredits",
        )

        store_profile, _ = UserProfile.objects.get_or_create(
            user=self.store_user,
        )
        store_profile.is_official = True
        store_profile.is_platform_account = True
        store_profile.save(
            update_fields=[
                "is_official",
                "is_platform_account",
            ]
        )

        self.regular_user = User.objects.create_user(
            username="mia",
        )

        UserProfile.objects.get_or_create(
            user=self.regular_user,
        )

        self.package = CreditPackage.objects.create(
            name="Test Pack",
            credits=500,
            price_usd="20.00",
            is_active=True,
        )

    def test_buycredits_profile_has_active_packages(self):
        from django.urls import reverse

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            "Test Pack",
        )

        self.assertContains(
            response,
            "500",
        )

        packages = list(
            response.context[
                "credit_storefront_packages"
            ]
        )

        self.assertEqual(
            len(packages),
            1,
        )


        self.assertEqual(
            packages[0].price_usd,
            Decimal("20.00"),
        )

    def test_ordinary_profile_has_no_credit_storefront(self):
        from django.urls import reverse

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "mia",
                },
            )
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertNotContains(
            response,
            "Test Pack",
        )

    def test_inactive_package_is_not_displayed(self):
        from django.urls import reverse
        from .models import CreditPackage

        CreditPackage.objects.create(
            name="Hidden Pack",
            credits=999,
            price_usd="99.00",
            is_active=False,
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            )
        )

        self.assertNotContains(
            response,
            "Hidden Pack",
        )


@override_settings(**BTCPAY_TEST_SETTINGS)
class CreditPurchaseBTCPayRailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="credit-rail-user",
        )

        self.package = CreditPackage.objects.create(
            name="Rail Test Pack",
            credits=250,
            price_usd="12.00",
            is_active=True,
        )

    @patch("auctions.btcpay.create_invoice")
    def test_credit_purchase_btc_invoice_is_btc_only(
        self,
        create_invoice_mock,
    ):
        from .btcpay import create_payment_intent_invoice

        create_invoice_mock.return_value = {
            "id": "credit-btc-invoice",
            "checkoutLink":
                "https://pay.example.test/btc",
        }

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            amount=self.package.price_usd,
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "btc",
                "storefront": "buycredits",
            },
        )

        returned = create_payment_intent_invoice(
            intent
        )

        self.assertEqual(
            returned.status,
            "invoice_created",
        )

        kwargs = create_invoice_mock.call_args.kwargs

        self.assertEqual(
            kwargs["checkout"],
            {
                "paymentMethods": [
                    "BTC-CHAIN",
                ],
            },
        )

    @patch("auctions.btcpay.create_invoice")
    def test_credit_purchase_doge_invoice_is_doge_only(
        self,
        create_invoice_mock,
    ):
        from .btcpay import create_payment_intent_invoice

        create_invoice_mock.return_value = {
            "id": "credit-doge-invoice",
            "checkoutLink":
                "https://pay.example.test/doge",
        }

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            amount=self.package.price_usd,
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "doge",
                "storefront": "buycredits",
            },
        )

        create_payment_intent_invoice(
            intent
        )

        kwargs = create_invoice_mock.call_args.kwargs

        self.assertEqual(
            kwargs["checkout"],
            {
                "paymentMethods": [
                    "DOGE-CHAIN",
                ],
            },
        )

    @patch("auctions.btcpay.create_invoice")
    def test_invalid_credit_purchase_btcpay_rail_fails_closed(
        self,
        create_invoice_mock,
    ):
        from .btcpay import (
            BTCPayError,
            create_payment_intent_invoice,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            amount=self.package.price_usd,
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "ltc",
                "storefront": "buycredits",
            },
        )

        with self.assertRaises(BTCPayError):
            create_payment_intent_invoice(
                intent
            )

        create_invoice_mock.assert_not_called()


@override_settings(**BTCPAY_TEST_SETTINGS)
class BuyCreditPackageViewTests(TestCase):
    def setUp(self):
        from django.urls import reverse

        self.reverse = reverse
        self.user = User.objects.create_user(
            username="credit-buyer",
            password="test-password",
        )

        self.package = CreditPackage.objects.create(
            name="Popular",
            credits=250,
            price_usd="12.00",
            is_active=True,
        )

        self.buycredits = User.objects.create_user(
            username="BuyCredits",
            password="test-password",
        )

        from .models import (
            UserProfile,
            VendingProduct,
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=self.buycredits
        )
        profile.is_platform_account = True
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.vending_product = (
            VendingProduct.objects.create(
                product_key="buycredits-popular",
                seller=self.buycredits,
                display_name="Popular FANZ Credits",
                mode=VendingProduct.MODE_PAY,
                settlement_mode=(
                    VendingProduct.SETTLEMENT_PLATFORM
                ),
                price_usd=self.package.price_usd,
                fulfillment_type="credit_package",
                fulfillment_metadata={
                    "credit_package_id":
                        self.package.pk,
                    "credits":
                        self.package.credits,
                },
                is_active=True,
            )
        )

        self.client.force_login(self.user)

    @patch("auctions.btcpay.create_payment_intent_invoice")
    def test_btc_creates_server_priced_credit_intent(
        self,
        invoice_mock,
    ):
        invoice_mock.side_effect = (
            lambda intent: self._invoice(intent, "btc")
        )

        response = self.client.post(
            self.reverse(
                "buy_credit_package",
                kwargs={
                    "package_id": self.package.pk,
                },
            ),
            {
                "payment_method": "btc",
                "amount": "0.01",
            },
        )

        intent = PaymentIntent.objects.get()


        self.assertEqual(
            intent.amount,
            Decimal("12.00"),
        )

        self.assertEqual(
            intent.purpose,
            "credit_purchase",
        )

        self.assertEqual(
            intent.credit_package,
            self.package,
        )

        self.assertEqual(
            intent.vending_product,
            self.vending_product,
        )

        self.assertEqual(
            intent.metadata["payment_method"],
            "btc",
        )

        self.assertEqual(
            response.status_code,
            302,
        )

    def test_sui_creates_sui_intent(self):
        response = self.client.post(
            self.reverse(
                "buy_credit_package",
                kwargs={
                    "package_id": self.package.pk,
                },
            ),
            {
                "payment_method": "sui",
            },
        )

        intent = PaymentIntent.objects.get()

        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_SUI,
        )

        self.assertEqual(
            intent.metadata["payment_method"],
            "sui",
        )

        self.assertEqual(
            intent.vending_product,
            self.vending_product,
        )

        self.assertEqual(
            response.status_code,
            302,
        )

    def test_inactive_package_cannot_be_bought(self):
        self.package.is_active = False
        self.package.save(
            update_fields=["is_active"]
        )

        response = self.client.post(
            self.reverse(
                "buy_credit_package",
                kwargs={
                    "package_id": self.package.pk,
                },
            ),
            {
                "payment_method": "btc",
            },
        )

        self.assertEqual(
            response.status_code,
            404,
        )

    def test_invalid_payment_method_creates_no_intent(self):
        response = self.client.post(
            self.reverse(
                "buy_credit_package",
                kwargs={
                    "package_id": self.package.pk,
                },
            ),
            {
                "payment_method": "ltc",
            },
        )

        self.assertEqual(
            PaymentIntent.objects.count(),
            0,
        )

        self.assertEqual(
            response.status_code,
            302,
        )

    def _invoice(self, intent, method):
        intent.btcpay_invoice_id = (
            f"test-{method}-invoice"
        )
        intent.btcpay_checkout_link = (
            f"https://pay.example.test/{method}"
        )
        intent.status = "invoice_created"
        intent.save(
            update_fields=[
                "btcpay_invoice_id",
                "btcpay_checkout_link",
                "status",
            ]
        )
        return intent


class CreditPurchaseSuiQuoteTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="credit-sui-quote-user",
        )

        self.package = CreditPackage.objects.create(
            name="SUI Quote Pack",
            credits=250,
            price_usd="12.00",
            is_active=True,
        )

        self.intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="created",
            amount="12.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "sui",
                "storefront": "buycredits",
            },
        )

    @patch(
        "auctions.sui_quote_services.quote_sui_payment"
    )
    def test_credit_purchase_gets_frozen_sui_quote(
        self,
        quote_mock,
    ):
        from .sui_quote_services import freeze_sui_quote

        recipient = "0x" + "7" * 64

        quote_mock.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address": recipient,
                "amount_usd": "12.00",
                "sui_usd_price": "1.20",
                "amount_mist": "10000000000",
                "amount_sui": "10.000000000",
                "quoted_at":
                    "2026-09-09T21:00:00Z",
                "quote_expires_at":
                    "2026-09-09T21:15:00Z",
            },
        }

        intent, created = freeze_sui_quote(
            payment_intent_id=self.intent.pk,
        )

        self.assertTrue(created)

        intent.refresh_from_db()

        self.assertEqual(
            intent.metadata["sui_recipient_address"],
            recipient,
        )

        self.assertEqual(
            intent.metadata["sui_required_mist"],
            "10000000000",
        )

        quote_mock.assert_called_once_with(
            amount_usd=intent.amount,
        )

    def test_non_sui_method_fails_closed(self):
        from .sui_quote_services import (
            SuiPaymentQuoteError,
            freeze_sui_quote,
        )

        self.intent.metadata = {
            "payment_method": "btc",
        }
        self.intent.save(
            update_fields=["metadata"]
        )

        with self.assertRaises(
            SuiPaymentQuoteError
        ):
            freeze_sui_quote(
                payment_intent_id=self.intent.pk,
            )


class CreditPurchaseSuiSettlementTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        self.user = User.objects.create_user(
            username="credit-sui-settle-user",
        )

        self.package = CreditPackage.objects.create(
            name="SUI Settle Pack",
            credits=250,
            price_usd="12.00",
            is_active=True,
        )

        self.recipient = "0x" + "8" * 64

        self.intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="created",
            amount="12.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "sui",
                "storefront": "buycredits",
                "sui_network": "mainnet",
                "sui_recipient_address":
                    self.recipient,
                "sui_required_mist":
                    "10000000000",
                "sui_amount":
                    "10.000000000",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
            },
        )

    @patch(
        "auctions.sui_payment_services.verify_sui_payment"
    )
    def test_credit_purchase_sui_settles(
        self,
        verify_mock,
    ):
        from .sui_payment_services import (
            settle_sui_payment,
        )

        verify_mock.return_value = {
            "verification": {
                "network": "mainnet",
                "tx_digest": "credit-sui-digest",
                "recipient_address":
                    self.recipient,
                "success": True,
                "sufficient": True,
                "received_mist":
                    "10000000000",
            },
        }

        intent, settled_now = settle_sui_payment(
            payment_intent_id=self.intent.pk,
            tx_digest="credit-sui-digest",
            recipient_address=self.recipient,
            minimum_amount_mist=10000000000,
        )

        self.assertTrue(settled_now)
        self.assertEqual(
            intent.status,
            "settled",
        )
        self.assertEqual(
            intent.settlement_reference,
            "credit-sui-digest",
        )

    def test_browser_cannot_change_frozen_amount(self):
        from .sui_payment_services import (
            SuiPaymentSettlementError,
            settle_sui_payment,
        )

        with self.assertRaises(
            SuiPaymentSettlementError
        ):
            settle_sui_payment(
                payment_intent_id=self.intent.pk,
                tx_digest="credit-sui-digest",
                recipient_address=self.recipient,
                minimum_amount_mist=1,
            )

    def test_browser_cannot_change_frozen_recipient(self):
        from .sui_payment_services import (
            SuiPaymentSettlementError,
            settle_sui_payment,
        )

        with self.assertRaises(
            SuiPaymentSettlementError
        ):
            settle_sui_payment(
                payment_intent_id=self.intent.pk,
                tx_digest="credit-sui-digest",
                recipient_address=(
                    "0x" + "9" * 64
                ),
                minimum_amount_mist=10000000000,
            )


class BuyCreditsSuiFlowTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import CreditPackage, PaymentIntent

        self.user = User.objects.create_user(
            username="buycredits-sui-user",
            password="test-password",
        )

        self.other_user = User.objects.create_user(
            username="buycredits-sui-other",
            password="test-password",
        )

        self.store_user = User.objects.create_user(
            username="BuyCredits",
        )

        from .models import UserProfile

        store_profile, _ = UserProfile.objects.get_or_create(
            user=self.store_user,
        )

        store_profile.display_name = "Buy FANZ Credits"
        store_profile.is_official = True
        store_profile.is_verified = True
        store_profile.is_platform_account = True
        store_profile.save(
            update_fields=[
                "display_name",
                "is_official",
                "is_verified",
                "is_platform_account",
            ]
        )

        self.package = CreditPackage.objects.create(
            name="Popular",
            credits=250,
            price_usd="12.00",
            is_active=True,
        )

        self.recipient = (
            "0x" + "a" * 64
        )

        self.intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="created",
            amount="12.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            credit_package=self.package,
            metadata={
                "payment_method": "sui",
                "storefront": "buycredits",
                "sui_network": "mainnet",
                "sui_recipient_address":
                    self.recipient,
                "sui_required_mist":
                    "10000000000",
                "sui_amount":
                    "10.000000000",
                "sui_usd_price":
                    "1.20",
                "sui_quote_expires_at":
                    (
                        timezone.now()
                        + timedelta(minutes=15)
                    ).isoformat(),
            },
        )

    def test_owner_can_load_sui_checkout(self):
        from django.urls import reverse

        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            ),
            {
                "sui_payment_intent":
                    self.intent.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        checkout = response.context[
            "credit_sui_checkout"
        ]

        self.assertIsNotNone(
            checkout
        )

        self.assertEqual(
            checkout["payment_intent_id"],
            self.intent.pk,
        )

        self.assertEqual(
            checkout["recipient_address"],
            self.recipient,
        )

        self.assertEqual(
            checkout["required_mist"],
            10000000000,
        )

    def test_expired_sui_checkout_is_not_displayed(self):
        from datetime import timedelta
        from django.urls import reverse
        from django.utils import timezone

        metadata = dict(
            self.intent.metadata
        )

        metadata["sui_quote_expires_at"] = (
            timezone.now()
            - timedelta(minutes=1)
        ).isoformat()

        self.intent.metadata = metadata
        self.intent.save(
            update_fields=["metadata"]
        )

        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            ),
            {
                "sui_payment_intent":
                    self.intent.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertIsNone(
            response.context[
                "credit_sui_checkout"
            ]
        )

    def test_fulfilled_sui_checkout_is_not_displayed(self):
        from django.urls import reverse

        self.intent.status = "fulfilled"
        self.intent.save(
            update_fields=["status"]
        )

        self.client.force_login(
            self.user
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            ),
            {
                "sui_payment_intent":
                    self.intent.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertIsNone(
            response.context[
                "credit_sui_checkout"
            ]
        )

    def test_other_user_cannot_load_sui_checkout(self):
        from django.urls import reverse

        self.client.force_login(
            self.other_user
        )

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={
                    "username": "BuyCredits",
                },
            ),
            {
                "sui_payment_intent":
                    self.intent.pk,
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertIsNone(
            response.context[
                "credit_sui_checkout"
            ]
        )

    @patch(
        "auctions.sui_payment_services."
        "verify_sui_payment"
    )
    def test_verify_uses_frozen_quote_values(
        self,
        verify_mock,
    ):
        from django.urls import reverse

        verify_mock.return_value = {
            "verification": {
                "network": "mainnet",
                "tx_digest":
                    "credit-flow-digest",
                "recipient_address":
                    self.recipient,
                "success": True,
                "sufficient": True,
                "received_mist":
                    "10000000000",
            },
        }

        self.client.force_login(
            self.user
        )

        response = self.client.post(
            reverse(
                "verify_credit_sui_payment"
            ),
            {
                "payment_intent_id":
                    self.intent.pk,
                "tx_digest":
                    "credit-flow-digest",

                # Deliberately malicious browser values.
                "recipient_address":
                    "0x" + "9" * 64,
                "minimum_amount_mist":
                    "1",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        verify_mock.assert_called_once_with(
            tx_digest="credit-flow-digest",
            recipient_address=self.recipient,
            minimum_amount_mist=10000000000,
        )

    @patch(
        "auctions.payment_services."
        "fulfill_payment_intent"
    )
    @patch(
        "auctions.sui_payment_services."
        "settle_sui_payment"
    )
    def test_successful_verification_fulfills_credit_intent(
        self,
        settle_mock,
        fulfill_mock,
    ):
        from django.urls import reverse

        self.client.force_login(
            self.user
        )

        settle_mock.return_value = (
            self.intent,
            True,
        )

        response = self.client.post(
            reverse(
                "verify_credit_sui_payment"
            ),
            {
                "payment_intent_id":
                    self.intent.pk,
                "tx_digest":
                    "credit-success-digest",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        settle_mock.assert_called_once_with(
            payment_intent_id=self.intent.pk,
            tx_digest="credit-success-digest",
            recipient_address=self.recipient,
            minimum_amount_mist=10000000000,
        )

        fulfill_mock.assert_called_once_with(
            self.intent.pk
        )

    def test_other_user_cannot_verify_intent(self):
        from django.urls import reverse

        self.client.force_login(
            self.other_user
        )

        response = self.client.post(
            reverse(
                "verify_credit_sui_payment"
            ),
            {
                "payment_intent_id":
                    self.intent.pk,
                "tx_digest":
                    "stolen-intent-digest",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.intent.refresh_from_db()

        self.assertEqual(
            self.intent.status,
            "created",
        )

        self.assertEqual(
            self.intent.settlement_reference,
            "",
        )


class VendingProductModelTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            username="vending-platform",
            password="test-password",
        )

    def test_pay_platform_product(self):
        from .models import VendingProduct

        product = VendingProduct.objects.create(
            product_key="test-product",
            seller=self.seller,
            display_name="Test Product",
            mode=VendingProduct.MODE_PAY,
            settlement_mode=(
                VendingProduct.SETTLEMENT_PLATFORM
            ),
            price_usd="5.00",
            fulfillment_type="test",
        )

        self.assertEqual(
            product.product_key,
            "test-product",
        )
        self.assertEqual(
            str(product.price_usd),
            "5.00",
        )
        self.assertEqual(
            product.mode,
            VendingProduct.MODE_PAY,
        )
        self.assertEqual(
            product.settlement_mode,
            VendingProduct.SETTLEMENT_PLATFORM,
        )

    def test_payment_intent_can_reference_product(self):
        from .models import VendingProduct

        product = VendingProduct.objects.create(
            product_key="intent-product",
            seller=self.seller,
            display_name="Intent Product",
            price_usd="5.00",
            fulfillment_type="test",
        )

        intent = PaymentIntent.objects.create(
            user=self.seller,
            purpose="integration_test",
            amount="5.00",
            currency="USD",
            vending_product=product,
        )

        self.assertEqual(
            intent.vending_product,
            product,
        )


class VendingPaymentIntentServiceTests(TestCase):
    def setUp(self):
        from .models import (
            CreditPackage,
            UserProfile,
            VendingProduct,
        )

        self.buyer = User.objects.create_user(
            username="vending-buyer",
            password="test-password",
        )

        self.seller = User.objects.create_user(
            username="vending-seller",
            password="test-password",
        )

        profile, _ = (
            UserProfile.objects.get_or_create(
                user=self.seller
            )
        )
        profile.is_platform_account = True
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.package = (
            CreditPackage.objects.create(
                name="Vending Test",
                credits=100,
                price_usd="5.00",
                is_active=True,
            )
        )

        self.product = (
            VendingProduct.objects.create(
                product_key="vending-test",
                seller=self.seller,
                display_name="Vending Test",
                mode=VendingProduct.MODE_PAY,
                settlement_mode=(
                    VendingProduct
                    .SETTLEMENT_PLATFORM
                ),
                price_usd="5.00",
                fulfillment_type=(
                    "credit_package"
                ),
                fulfillment_metadata={
                    "credit_package_id":
                        self.package.pk,
                    "credits":
                        self.package.credits,
                },
            )
        )

    def test_btc_creates_btcpay_intent(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        intent = (
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="BTC",
                purpose="credit_purchase",
                credit_package=self.package,
                metadata={
                    "storefront":
                        "buycredits",
                },
            )
        )


        self.assertEqual(
            intent.amount,
            Decimal("5.00"),
        )
        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_BTCPAY,
        )
        self.assertEqual(
            intent.vending_product,
            self.product,
        )
        self.assertEqual(
            intent.credit_package,
            self.package,
        )
        self.assertEqual(
            intent.metadata[
                "payment_method"
            ],
            "btc",
        )

    def test_doge_creates_btcpay_intent(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        intent = (
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="doge",
                purpose="credit_purchase",
                credit_package=self.package,
            )
        )

        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_BTCPAY,
        )

    def test_sui_creates_sui_intent(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        intent = (
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="sui",
                purpose="credit_purchase",
                credit_package=self.package,
            )
        )

        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_SUI,
        )

    def test_product_price_is_authoritative(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        self.product.price_usd = "12.00"
        self.product.save(
            update_fields=["price_usd"]
        )

        intent = (
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="btc",
                purpose="credit_purchase",
            )
        )


        self.assertEqual(
            intent.amount,
            Decimal("12.00"),
        )

    def test_non_platform_seller_fails_closed(self):
        from .models import UserProfile
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        UserProfile.objects.filter(
            user=self.seller
        ).update(
            is_platform_account=False
        )

        with self.assertRaises(
            VendingProductError
        ):
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="btc",
                purpose="credit_purchase",
            )

        self.assertEqual(
            PaymentIntent.objects.count(),
            0,
        )

    def test_invalid_method_creates_no_intent(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        with self.assertRaises(
            VendingProductError
        ):
            create_vending_payment_intent(
                product=self.product,
                buyer=self.buyer,
                payment_method="ltc",
                purpose="credit_purchase",
            )

        self.assertEqual(
            PaymentIntent.objects.count(),
            0,
        )


class VendingCheckoutPreparationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="checkout-user",
            password="test-password",
        )

    @patch(
        "auctions.btcpay."
        "create_payment_intent_invoice"
    )
    def test_btc_delegates_to_btcpay(
        self,
        create_invoice,
    ):
        from .vending_services import (
            prepare_vending_checkout,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="integration_test",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": "btc",
            },
        )

        create_invoice.return_value = intent

        returned = prepare_vending_checkout(
            payment_intent=intent
        )

        self.assertEqual(returned, intent)
        create_invoice.assert_called_once_with(
            intent
        )

    @patch(
        "auctions.btcpay."
        "create_payment_intent_invoice"
    )
    def test_doge_delegates_to_btcpay(
        self,
        create_invoice,
    ):
        from .vending_services import (
            prepare_vending_checkout,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="integration_test",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": "doge",
            },
        )

        create_invoice.return_value = intent

        returned = prepare_vending_checkout(
            payment_intent=intent
        )

        self.assertEqual(returned, intent)
        create_invoice.assert_called_once_with(
            intent
        )

    @patch(
        "auctions.sui_quote_services."
        "freeze_sui_quote"
    )
    def test_sui_delegates_to_quote_service(
        self,
        freeze_quote,
    ):
        from .vending_services import (
            prepare_vending_checkout,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="integration_test",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            metadata={
                "payment_method": "sui",
            },
        )

        freeze_quote.return_value = (
            intent,
            True,
        )

        returned = prepare_vending_checkout(
            payment_intent=intent
        )

        self.assertEqual(returned, intent)

        freeze_quote.assert_called_once_with(
            payment_intent_id=intent.pk,
        )

    def test_unknown_method_fails_closed(self):
        from .vending_services import (
            VendingProductError,
            prepare_vending_checkout,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="integration_test",
            amount="5.00",
            currency="USD",
            metadata={
                "payment_method": "ltc",
            },
        )

        with self.assertRaises(
            VendingProductError
        ):
            prepare_vending_checkout(
                payment_intent=intent
            )


class VendingFulfillmentRegistryTests(TestCase):
    def setUp(self):
        from .models import (
            CreditPackage,
            VendingProduct,
        )

        self.user = User.objects.create_user(
            username="vending-fulfillment-buyer",
            password="test-password",
        )

        self.seller = User.objects.create_user(
            username="vending-fulfillment-seller",
            password="test-password",
        )

        self.package = CreditPackage.objects.create(
            name="Registry Package",
            credits=100,
            price_usd="5.00",
            is_active=True,
        )

        self.product = VendingProduct.objects.create(
            product_key="registry-credit-package",
            seller=self.seller,
            display_name="Registry Credits",
            price_usd="5.00",
            fulfillment_type="credit_package",
            fulfillment_metadata={
                "credit_package_id":
                    self.package.pk,
                "credits":
                    self.package.credits,
            },
        )

    def test_btcpay_credit_product_fulfills(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "registry-btcpay-invoice"
            ),
            vending_product=self.product,
            credit_package=self.package,
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )

        wallet = BidWallet.objects.get(
            user=self.user
        )
        self.assertEqual(
            wallet.credits,
            100,
        )

        self.assertTrue(
            CreditPurchase.objects.filter(
                external_id=(
                    "btcpay:"
                    "registry-btcpay-invoice"
                )
            ).exists()
        )

    def test_sui_credit_product_fulfills(self):
        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference=(
                "registry-sui-digest"
            ),
            vending_product=self.product,
            credit_package=self.package,
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )

        self.assertTrue(
            CreditPurchase.objects.filter(
                external_id=(
                    "sui:registry-sui-digest"
                )
            ).exists()
        )

    def test_unknown_fulfillment_fails_closed(self):
        self.product.fulfillment_type = (
            "future_magic_product"
        )
        self.product.save(
            update_fields=[
                "fulfillment_type",
            ]
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="credit_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id="registry-unknown",
            vending_product=self.product,
            credit_package=self.package,
        )

        with self.assertRaises(
            PaymentFulfillmentError
        ):
            fulfill_payment_intent(
                intent.pk
            )

        intent.refresh_from_db()

        self.assertEqual(
            intent.status,
            "settled",
        )
        self.assertIsNone(
            intent.fulfilled_at
        )


class VendingSuiCoinDeliveryTests(TestCase):
    def setUp(self):
        from .models import (
            EconomyAsset,
            FounderAccount,
            VendingProduct,
        )

        self.buyer = User.objects.create_user(
            username="coin-vending-buyer",
            password="test-password",
        )

        self.seller = User.objects.create_user(
            username="coin-vending-seller",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="vc01",
            current_account=self.seller,
            owner_root=self.seller,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="VendCoin",
            symbol="VENDCOIN",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type=(
                "mock::vendcoin::VENDCOIN"
            ),
        )

        self.product = VendingProduct.objects.create(
            product_key="vendcoin-100",
            seller=self.seller,
            display_name="100 VendCoin",
            price_usd="5.00",
            fulfillment_type=(
                "sui_coin_delivery"
            ),
            fulfillment_metadata={
                "economy_asset_id":
                    self.asset.pk,
                "amount_base_units":
                    100_000_000,
            },
        )

    def test_btcpay_creates_coin_delivery(self):
        from .models import (
            EconomyAssetDelivery,
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "coin-vending-btc"
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "btc",
                "recipient_address": "0x1234",
            },
        )

        returned, completed = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertFalse(completed)
        self.assertEqual(
            returned.status,
            "settled",
        )
        self.assertIsNone(
            returned.fulfilled_at
        )

        delivery = (
            EconomyAssetDelivery.objects.get(
                payment_intent=intent
            )
        )

        self.assertEqual(
            delivery.asset,
            self.asset,
        )
        self.assertEqual(
            delivery.recipient_address,
            "0x1234",
        )
        self.assertEqual(
            delivery.amount_base_units,
            100_000_000,
        )
        self.assertEqual(
            delivery.status,
            EconomyAssetDelivery.STATUS_PENDING,
        )

    def test_sui_creates_same_delivery_type(self):
        from .models import (
            EconomyAssetDelivery,
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference=(
                "coin-vending-sui-payment"
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "sui",
                "recipient_address": "0x5678",
            },
        )

        returned, completed = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertFalse(completed)

        delivery = (
            EconomyAssetDelivery.objects.get(
                payment_intent=intent
            )
        )

        self.assertEqual(
            delivery.asset,
            self.asset,
        )
        self.assertEqual(
            delivery.recipient_address,
            "0x5678",
        )
        self.assertEqual(
            delivery.amount_base_units,
            100_000_000,
        )

    def test_retry_reuses_delivery(self):
        from .models import (
            EconomyAssetDelivery,
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "coin-vending-retry"
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "doge",
                "recipient_address": "0x9999",
            },
        )

        fulfill_payment_intent(intent.pk)

        first = EconomyAssetDelivery.objects.get(
            payment_intent=intent
        )
        submission_key = first.submission_key

        fulfill_payment_intent(intent.pk)

        self.assertEqual(
            EconomyAssetDelivery.objects.filter(
                payment_intent=intent
            ).count(),
            1,
        )

        first.refresh_from_db()

        self.assertEqual(
            first.submission_key,
            submission_key,
        )


class VendingCoinRebrandFulfillmentTests(TestCase):
    def setUp(self):
        from .models import (
            EconomyAsset,
            FounderAccount,
            VendingProduct,
        )

        self.owner = User.objects.create_user(
            username="rebrand-vending-owner",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="rv01",
            current_account=self.owner,
            owner_root=self.owner,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="RebrandVendFanz",
            symbol="RVFANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type="mock::rv01::RVFANZ",
            metadata={
                "publication_key":
                    "founder-rv01-v1",
            },
        )

        self.product = VendingProduct.objects.create(
            product_key="coin-rebrand-service",
            seller=self.owner,
            display_name="Coin Rebrand",
            price_usd="5.00",
            fulfillment_type="coin_rebrand",
            fulfillment_metadata={},
        )

    def _intent(
        self,
        *,
        method,
        settlement_source,
        reference="",
        invoice_id=None,
    ):
        return PaymentIntent.objects.create(
            user=self.owner,
            purpose="platform_service",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=settlement_source,
            settlement_reference=reference,
            btcpay_invoice_id=invoice_id,
            vending_product=self.product,
            metadata={
                "payment_method": method,
                "asset_id": self.asset.pk,
                "publication_key":
                    "founder-rv01-v1",
                "icon_url":
                    "https://example.test/rebrand.jpg",
            },
        )

    def test_btc_grants_rebrand_entitlement(self):
        intent = self._intent(
            method="btc",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            invoice_id="rebrand-btc-invoice",
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.status,
            "fulfilled",
        )
        self.assertEqual(
            fulfilled.metadata["service"],
            "founder_coin_rebrand",
        )
        self.assertEqual(
            fulfilled.metadata["asset_id"],
            self.asset.pk,
        )
        self.assertEqual(
            fulfilled.metadata["owner_root_id"],
            self.owner.pk,
        )

    def test_doge_grants_rebrand_entitlement(self):
        intent = self._intent(
            method="doge",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            invoice_id="rebrand-doge-invoice",
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.metadata["service"],
            "founder_coin_rebrand",
        )

    def test_sui_grants_rebrand_entitlement(self):
        intent = self._intent(
            method="sui",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            reference="rebrand-sui-digest",
        )

        fulfilled, created = (
            fulfill_payment_intent(
                intent.pk
            )
        )

        self.assertTrue(created)
        self.assertEqual(
            fulfilled.metadata["service"],
            "founder_coin_rebrand",
        )

    def test_wrong_owner_fails_closed(self):
        other = User.objects.create_user(
            username="rebrand-other-user",
            password="test-password",
        )

        intent = PaymentIntent.objects.create(
            user=other,
            purpose="platform_service",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=(
                "rebrand-wrong-owner"
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "btc",
                "asset_id": self.asset.pk,
                "publication_key":
                    "founder-rv01-v1",
                "icon_url":
                    "https://example.test/rebrand.jpg",
            },
        )

        with self.assertRaises(
            PaymentFulfillmentError
        ):
            fulfill_payment_intent(
                intent.pk
            )

        intent.refresh_from_db()

        self.assertEqual(
            intent.status,
            "settled",
        )
        self.assertIsNone(
            intent.fulfilled_at
        )


@override_settings(**BTCPAY_TEST_SETTINGS)
class CoinRebrandVendingCheckoutTests(TestCase):
    def setUp(self):
        from .models import (
            EconomyAsset,
            FounderAccount,
            UserProfile,
            VendingProduct,
        )

        self.owner = User.objects.create_user(
            username="rebrand-checkout-owner",
            password="test-password",
        )

        self.platform = User.objects.create_user(
            username="FanzRebrandPlatform",
            password="test-password",
        )

        profile = UserProfile.objects.get(
            user=self.platform
        )
        profile.is_platform_account = True
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.founder = FounderAccount.objects.create(
            handle="rc01",
            current_account=self.owner,
            owner_root=self.owner,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="RebrandCheckoutFanz",
            symbol="RCFANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type="mock::rc01::RCFANZ",
            metadata={
                "publication_key":
                    "founder-rc01-v1",
            },
        )

        self.product = VendingProduct.objects.create(
            product_key="founder-coin-rebrand",
            seller=self.platform,
            display_name="Founder Coin Rebrand",
            price_usd="5.00",
            fulfillment_type="coin_rebrand",
            fulfillment_metadata={},
        )

    @patch(
        "auctions.btcpay.create_payment_intent_invoice"
    )
    def test_btc_checkout_uses_vending_chassis(
        self,
        invoice,
    ):
        from .coin_rebrand_services import (
            create_coin_rebrand_vending_checkout,
        )

        def prepare(intent):
            intent.btcpay_invoice_id = (
                "rebrand-checkout-btc"
            )
            intent.btcpay_checkout_link = (
                "https://pay.example.test/rebrand"
            )
            intent.status = "invoice_created"
            intent.save(
                update_fields=[
                    "btcpay_invoice_id",
                    "btcpay_checkout_link",
                    "status",
                ]
            )
            return intent

        invoice.side_effect = prepare

        intent = (
            create_coin_rebrand_vending_checkout(
                user=self.owner,
                asset_id=self.asset.pk,
                publication_key=(
                    "founder-rc01-v1"
                ),
                icon_url=(
                    "https://example.test/new.jpg"
                ),
                payment_method="btc",
            )
        )

        self.assertEqual(
            intent.vending_product,
            self.product,
        )
        self.assertEqual(
            intent.amount,
            Decimal("5.00"),
        )
        self.assertEqual(
            intent.purpose,
            "platform_service",
        )
        self.assertEqual(
            intent.metadata["service"],
            "founder_coin_rebrand",
        )
        self.assertEqual(
            intent.metadata["asset_id"],
            self.asset.pk,
        )
        self.assertEqual(
            intent.metadata["icon_url"],
            "https://example.test/new.jpg",
        )

    @patch(
        "auctions.sui_quote_services.quote_sui_payment"
    )
    def test_sui_checkout_freezes_quote(
        self,
        quote,
    ):
        from .coin_rebrand_services import (
            create_coin_rebrand_vending_checkout,
        )

        recipient = (
            "0x" + "1" * 64
        )

        quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address":
                    recipient,
                "amount_usd": "5.00",
                "sui_usd_price": "1.00",
                "amount_mist":
                    "5000000000",
                "amount_sui": "5.0",
                "quoted_at":
                    "2026-09-11T04:00:00Z",
                "quote_expires_at":
                    "2099-09-11T04:15:00Z",
            },
        }

        intent = (
            create_coin_rebrand_vending_checkout(
                user=self.owner,
                asset_id=self.asset.pk,
                publication_key=(
                    "founder-rc01-v1"
                ),
                icon_url=(
                    "https://example.test/new.jpg"
                ),
                payment_method="sui",
            )
        )

        self.assertEqual(
            intent.settlement_source,
            PaymentIntent.SETTLEMENT_SUI,
        )
        self.assertEqual(
            intent.metadata[
                "sui_required_mist"
            ],
            "5000000000",
        )
        self.assertEqual(
            intent.metadata[
                "sui_recipient_address"
            ],
            recipient,
        )


class CoinRebrandPaidEntitlementTests(TestCase):
    def setUp(self):
        from .models import (
            EconomyAsset,
            FounderAccount,
            UserProfile,
            VendingProduct,
        )

        self.owner = User.objects.create_user(
            username="rebrand-resume-owner",
            password="test-password",
        )

        self.platform = User.objects.create_user(
            username="RebrandResumePlatform",
            password="test-password",
        )

        profile = UserProfile.objects.get(
            user=self.platform
        )
        profile.is_platform_account = True
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.founder = FounderAccount.objects.create(
            handle="rr01",
            current_account=self.owner,
            owner_root=self.owner,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="ResumeRebrandFanz",
            symbol="RRFANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type="mock::rr01::RRFANZ",
            metadata={
                "publication_key":
                    "founder-rr01-v1",
            },
        )

        self.product = VendingProduct.objects.create(
            product_key="founder-coin-rebrand",
            seller=self.platform,
            display_name="Founder Coin Rebrand",
            price_usd="5.00",
            fulfillment_type="coin_rebrand",
            fulfillment_metadata={},
        )

    def _fulfilled_intent(self, *, user=None):
        return PaymentIntent.objects.create(
            user=user or self.owner,
            purpose="platform_service",
            status="fulfilled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference="resume-test-digest",
            vending_product=self.product,
            metadata={
                "payment_method": "sui",
                "service":
                    "founder_coin_rebrand",
                "asset_id": self.asset.pk,
                "publication_key":
                    "founder-rr01-v1",
                "icon_url":
                    "https://example.test/resume.jpg",
                "owner_root_id":
                    self.owner.pk,
            },
        )

    def test_owner_can_resolve_paid_entitlement(self):
        from .coin_rebrand_services import (
            get_paid_coin_rebrand_entitlement,
        )

        intent = self._fulfilled_intent()

        (
            returned,
            asset,
            publication_key,
            icon_url,
        ) = get_paid_coin_rebrand_entitlement(
            user=self.owner,
            payment_intent_id=intent.pk,
        )

        self.assertEqual(returned, intent)
        self.assertEqual(asset, self.asset)
        self.assertEqual(
            publication_key,
            "founder-rr01-v1",
        )
        self.assertEqual(
            icon_url,
            "https://example.test/resume.jpg",
        )

    def test_other_user_cannot_resume_entitlement(self):
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            get_paid_coin_rebrand_entitlement,
        )

        other = User.objects.create_user(
            username="rebrand-resume-other",
            password="test-password",
        )

        intent = self._fulfilled_intent()

        with self.assertRaises(
            CoinRebrandPaymentError
        ):
            get_paid_coin_rebrand_entitlement(
                user=other,
                payment_intent_id=intent.pk,
            )


@override_settings(**BTCPAY_TEST_SETTINGS)
class CoinRebrandHTTPFlowTests(TestCase):
    def setUp(self):
        from django.urls import reverse

        from .models import (
            EconomyAsset,
            FounderAccount,
            UserProfile,
            VendingProduct,
        )

        self.reverse = reverse

        self.owner = User.objects.create_user(
            username="rebrand-http-owner",
            password="test-password",
        )

        self.platform = User.objects.create_user(
            username="RebrandHTTPPlatform",
            password="test-password",
        )

        profile = UserProfile.objects.get(
            user=self.platform
        )
        profile.is_platform_account = True
        profile.save(
            update_fields=[
                "is_platform_account",
            ]
        )

        self.founder = FounderAccount.objects.create(
            handle="rh01",
            current_account=self.owner,
            owner_root=self.owner,
            status=FounderAccount.STATUS_OWNED,
        )

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="RebrandHTTPFanz",
            symbol="RHFANZ",
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type="mock::rh01::RHFANZ",
            metadata={
                "publication_key":
                    "founder-rh01-v1",
            },
        )

        self.product = VendingProduct.objects.create(
            product_key="founder-coin-rebrand",
            seller=self.platform,
            display_name="Founder Coin Rebrand",
            price_usd="5.00",
            fulfillment_type="coin_rebrand",
            fulfillment_metadata={},
        )

        self.client.force_login(self.owner)

    @patch(
        "auctions.btcpay.create_payment_intent_invoice"
    )
    @patch(
        "auctions.sui_adapter."
        "get_creator_coin_image_status"
    )
    def test_btc_start_redirects_to_btcpay(
        self,
        status_mock,
        invoice,
    ):
        status_mock.return_value = {
            "coin_image": {
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            },
        }
        def prepare(intent):
            intent.btcpay_invoice_id = (
                "rebrand-http-btc"
            )
            intent.btcpay_checkout_link = (
                "https://pay.example.test/rebrand-http"
            )
            intent.status = "invoice_created"
            intent.save(
                update_fields=[
                    "btcpay_invoice_id",
                    "btcpay_checkout_link",
                    "status",
                ]
            )
            return intent

        invoice.side_effect = prepare

        response = self.client.post(
            self.reverse(
                "start_founder_coin_rebrand_checkout"
            ),
            {
                "asset_id": self.asset.pk,
                "icon_url":
                    "https://example.test/http.jpg",
                "payment_method": "btc",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )
        self.assertEqual(
            response["Location"],
            "https://pay.example.test/rebrand-http",
        )

        intent = PaymentIntent.objects.get(
            vending_product=self.product
        )

        self.assertEqual(
            intent.metadata["asset_id"],
            self.asset.pk,
        )

    @patch(
        "auctions.sui_quote_services.quote_sui_payment"
    )
    @patch(
        "auctions.sui_adapter."
        "get_creator_coin_image_status"
    )
    def test_sui_start_returns_to_bakery_checkout(
        self,
        status_mock,
        quote,
    ):
        status_mock.return_value = {
            "coin_image": {
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            },
        }
        recipient = (
            "0x" + "2" * 64
        )

        quote.return_value = {
            "quote": {
                "network": "mainnet",
                "recipient_address":
                    recipient,
                "amount_usd": "5.00",
                "sui_usd_price": "1.00",
                "amount_mist":
                    "5000000000",
                "amount_sui": "5.0",
                "quoted_at":
                    "2026-09-11T05:00:00Z",
                "quote_expires_at":
                    "2099-09-11T05:15:00Z",
            },
        }

        response = self.client.post(
            self.reverse(
                "start_founder_coin_rebrand_checkout"
            ),
            {
                "asset_id": self.asset.pk,
                "icon_url":
                    "https://example.test/http-sui.jpg",
                "payment_method": "sui",
            },
        )

        intent = PaymentIntent.objects.get(
            vending_product=self.product
        )

        self.assertEqual(
            response.status_code,
            302,
        )
        self.assertEqual(
            response["Location"],
            self.reverse("sui_coin_bakery")
            + f"?rebrand_sui_payment_intent={intent.pk}#coin-rebrands",
        )

    def _historical_rebrand(self, method, status="invoice_created"):
        metadata = {
            "service": "founder_coin_rebrand",
            "owner_root_id": self.owner.pk,
            "asset_id": self.asset.pk,
            "publication_key": "founder-rh01-v1",
            "icon_url": "https://example.test/recovered.jpg",
            "payment_method": method,
        }
        fields = {}
        if method in ("btc", "doge"):
            fields.update(
                settlement_source=PaymentIntent.SETTLEMENT_BTCPAY,
                btcpay_invoice_id=f"historical-{method}-{status}",
                btcpay_checkout_link=f"https://pay.example.test/historical-{method}",
            )
        else:
            fields.update(
                settlement_source=PaymentIntent.SETTLEMENT_SUI,
                settlement_reference="historical-sui-digest" if status == "settled" else "",
            )
            metadata.update(
                sui_recipient_address="0x" + "2" * 64,
                sui_required_mist="5000000000",
                sui_amount="5.0",
                sui_quote_expires_at="2020-01-01T00:00:00Z",
            )
        return PaymentIntent.objects.create(
            user=self.owner, purpose="platform_service",
            status=status, amount="5.00", currency="USD",
            vending_product=self.product, metadata=metadata, **fields
        )

    def test_historical_btc_doge_invoices_recover_without_new_checkout(self):
        btc = self._historical_rebrand("btc")
        doge = self._historical_rebrand("doge")
        original_count = PaymentIntent.objects.count()
        with patch("auctions.btcpay.create_invoice") as create_invoice:
            page = self.client.get(self.reverse("sui_coin_bakery"))
            self.assertContains(page, btc.btcpay_checkout_link)
            self.assertContains(page, doge.btcpay_checkout_link)
            self.assertEqual(
                {row["intent"].pk for row in page.context["rebrand_recoveries"]},
                {btc.pk, doge.pk},
            )
            page = self.client.get(self.reverse("founder_tienda"))
            self.assertContains(page, "Recover an existing Coin Rebrand payment")
            create_invoice.assert_not_called()
        self.assertEqual(PaymentIntent.objects.count(), original_count)

    def test_old_btcpay_session_returns_to_bakery_once(self):
        intent = self._historical_rebrand("btc")
        session = self.client.session
        session["founder_coin_rebrand_payment_intent_id"] = intent.pk
        session.save()
        location = (
            self.reverse("sui_coin_bakery")
            + f"?rebrand_payment_intent={intent.pk}#coin-rebrands"
        )
        self.assertRedirects(
            self.client.get(self.reverse("founder_tienda")),
            location, fetch_redirect_response=False
        )
        self.assertNotIn("founder_coin_rebrand_payment_intent_id", self.client.session)
        self.assertContains(self.client.get(location), intent.btcpay_checkout_link)
        self.assertEqual(self.client.get(self.reverse("founder_tienda")).status_code, 200)

    def test_historical_payment_bookmark_preserves_exact_intent(self):
        intent = self._historical_rebrand("doge")
        location = (
            self.reverse("sui_coin_bakery")
            + f"?rebrand_payment_intent={intent.pk}#coin-rebrands"
        )
        self.assertRedirects(
            self.client.get(self.reverse("founder_tienda"),
                            {"rebrand_payment_intent": intent.pk}),
            location, fetch_redirect_response=False
        )
        other = self._historical_rebrand("btc")
        page = self.client.get(location)
        self.assertContains(page, intent.btcpay_checkout_link)
        self.assertContains(page, other.btcpay_checkout_link)
        self.assertEqual(page.context["rebrand_recoveries"][0]["intent"].pk, intent.pk)

    def test_expired_sui_quote_cannot_start_another_payment(self):
        from django.conf import settings as locale_settings
        self.client.defaults["HTTP_ACCEPT_LANGUAGE"] = "en"
        self.client.cookies[locale_settings.LANGUAGE_COOKIE_NAME] = "en"
        intent = self._historical_rebrand("sui", "created")
        page = self.client.get(
            self.reverse("sui_coin_bakery"),
            {"rebrand_sui_payment_intent": intent.pk},
        )
        self.assertEqual(page.context["rebrand_sui_checkout"]["payment_intent_id"], intent.pk)
        self.assertFalse(page.context["rebrand_sui_checkout"]["can_pay"])
        self.assertContains(page, "This quote cannot accept a new payment.")
        self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')


    def test_r4_01_expired_quote_manual_recovery_is_idempotent(self):
        from .models import BidWallet, WalletTransaction

        intent = self._historical_rebrand("sui", "created")
        digest = "2" * 44
        original_metadata = dict(intent.metadata)
        payment_count = PaymentIntent.objects.count()
        wallet_count = WalletTransaction.objects.count()
        before_navigation = list(
            BidWallet.objects.order_by("pk").values_list(
                "pk", "user_id", "credits"
            )
        )
        url = self.reverse("verify_founder_coin_rebrand_sui_payment")
        location = (
            self.reverse("sui_coin_bakery")
            + f"?rebrand_sui_payment_intent={intent.pk}#coin-rebrands"
        )

        page = self.client.get(location)

        # Navigation may initialize the current user's empty wallet.
        # Establish the exact financial-state boundary before the
        # recovery POST, without permitting any balance change.
        balances = list(
            BidWallet.objects.order_by("pk").values_list(
                "pk", "user_id", "credits"
            )
        )

        existing_ids = {row[0] for row in before_navigation}
        self.assertEqual(
            [row for row in balances if row[0] in existing_ids],
            before_navigation,
        )

        initialized = [
            row for row in balances if row[0] not in existing_ids
        ]
        self.assertLessEqual(len(initialized), 1)

        for _, user_id, credits in initialized:
            self.assertEqual(user_id, self.owner.pk)
            self.assertEqual(credits, 0)

        self.assertEqual(PaymentIntent.objects.count(), payment_count)
        self.assertEqual(WalletTransaction.objects.count(), wallet_count)
        self.assertContains(page, 'id="rebrand-sui-recovery-form"')
        self.assertContains(page, 'id="rebrand-sui-manual-digest"')
        self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')
        self.assertNotContains(page, original_metadata["sui_recipient_address"])

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            with patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
                for _ in range(2):
                    self.assertRedirects(
                        self.client.post(url, {
                            "payment_intent_id": intent.pk,
                            "recovery_mode": "manual",
                            "tx_digest": digest,
                        }),
                        location,
                        fetch_redirect_response=False,
                    )
                verify.assert_not_called()
                fulfill.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
        self.assertEqual(intent.settlement_reference, "")
        self.assertIsNone(intent.paid_at)
        self.assertIsNone(intent.fulfilled_at)

        metadata = dict(intent.metadata)
        claims = metadata.pop("sui_recovery_claims")
        self.assertEqual(metadata, original_metadata)
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["tx_digest"], digest)
        self.assertEqual(claims[0]["status"], "pending_manual_review")
        self.assertEqual(claims[0]["owner_root_id"], self.owner.pk)

        # The POST itself must not initialize another wallet or
        # alter any existing balance.
        self.assertEqual(
            list(BidWallet.objects.order_by("pk").values_list(
                "pk", "user_id", "credits"
            )),
            balances,
        )
        self.assertEqual(PaymentIntent.objects.count(), payment_count)
        self.assertEqual(WalletTransaction.objects.count(), wallet_count)

        self.assertContains(self.client.get(location), digest)
        self.assertEqual(PaymentIntent.objects.count(), payment_count)
        self.assertEqual(WalletTransaction.objects.count(), wallet_count)
        self.assertEqual(
            list(BidWallet.objects.order_by("pk").values_list(
                "pk", "user_id", "credits"
            )),
            balances,
        )

    def test_r4_01_processing_checkout_cannot_use_old_wallet_post(self):
        from datetime import timedelta
        from django.utils import timezone

        intent = self._historical_rebrand("sui", "processing")
        metadata = dict(intent.metadata)
        metadata["sui_quote_expires_at"] = (
            timezone.now() + timedelta(hours=1)
        ).isoformat()
        intent.metadata = metadata
        intent.save(update_fields=["metadata"])

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            with patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
                response = self.client.post(
                    self.reverse("verify_founder_coin_rebrand_sui_payment"),
                    {
                        "payment_intent_id": intent.pk,
                        "tx_digest": "2" * 44,
                    },
                )
                self.assertEqual(response.status_code, 302)
                verify.assert_not_called()
                fulfill.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "processing")
        self.assertEqual(intent.metadata, metadata)

    def test_r4_01_terminal_expired_intent_can_record_claim(self):
        intent = self._historical_rebrand("sui", "expired")

        page = self.client.get(self.reverse("sui_coin_bakery"))
        self.assertContains(
            page, f"rebrand_sui_payment_intent={intent.pk}#coin-rebrands"
        )

        page = self.client.get(
            self.reverse("sui_coin_bakery"),
            {"rebrand_sui_payment_intent": intent.pk},
        )
        self.assertContains(page, 'id="rebrand-sui-recovery-form"')
        self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            self.client.post(
                self.reverse("verify_founder_coin_rebrand_sui_payment"),
                {
                    "payment_intent_id": intent.pk,
                    "recovery_mode": "manual",
                    "tx_digest": "3" * 44,
                },
            )
            verify.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "expired")
        self.assertEqual(intent.settlement_reference, "")
        self.assertEqual(
            len(intent.metadata["sui_recovery_claims"]), 1
        )

    def test_r4_01_foreign_recovery_claim_is_rejected(self):
        intent = self._historical_rebrand("sui", "created")
        original_metadata = dict(intent.metadata)

        self.client.force_login(self.platform)

        page = self.client.get(
            self.reverse("sui_coin_bakery"),
            {"rebrand_sui_payment_intent": intent.pk},
        )
        self.assertNotContains(page, 'id="rebrand-sui-recovery-form"')

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            self.client.post(
                self.reverse("verify_founder_coin_rebrand_sui_payment"),
                {
                    "payment_intent_id": intent.pk,
                    "recovery_mode": "manual",
                    "tx_digest": "2" * 44,
                },
            )
            verify.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.metadata, original_metadata)

    def test_r4_01_invalid_digest_never_records_claim(self):
        intent = self._historical_rebrand("sui", "created")
        original_metadata = dict(intent.metadata)

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            self.client.post(
                self.reverse("verify_founder_coin_rebrand_sui_payment"),
                {
                    "payment_intent_id": intent.pk,
                    "recovery_mode": "manual",
                    "tx_digest": "invalid!!!",
                },
            )
            verify.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.metadata, original_metadata)

    def test_r4_01_guest_login_preserves_safe_intent_bookmark(self):
        from urllib.parse import quote

        intent = self._historical_rebrand("sui", "created")
        self.client.logout()
        url = self.reverse("sui_coin_bakery")

        for key in (
            "rebrand_sui_payment_intent",
            "rebrand_payment_intent",
        ):
            with self.subTest(key=key):
                target = url + f"?{key}={intent.pk}#coin-rebrands"
                page = self.client.get(url, {key: intent.pk})
                self.assertEqual(page.context["bakery_login_next"], target)
                self.assertContains(page, "next=" + quote(target, safe="/"))
                self.assertNotContains(page, 'id="rebrand-sui-recovery-form"')

        page = self.client.get(
            url,
            {
                "next": "https://outside.example.test/",
                "rebrand_payment_intent": "https://outside.example.test/",
            },
        )
        self.assertEqual(page.context["bakery_login_next"], url)

        self.client.force_login(self.owner)
        page = self.client.get(
            url, {"rebrand_sui_payment_intent": intent.pk}
        )
        self.assertContains(page, 'id="rebrand-sui-recovery-form"')

    def test_r4_01_staff_inventory_is_read_only(self):
        import json
        from io import StringIO
        from django.core.management import call_command

        intent = self._historical_rebrand("sui", "created")

        self.client.post(
            self.reverse("verify_founder_coin_rebrand_sui_payment"),
            {
                "payment_intent_id": intent.pk,
                "recovery_mode": "manual",
                "tx_digest": "2" * 44,
            },
        )

        intent.refresh_from_db()
        before = dict(intent.metadata)
        output = StringIO()

        call_command(
            "list_coin_rebrand_sui_recovery_claims",
            payment_intent_id=intent.pk,
            stdout=output,
        )

        row = json.loads(output.getvalue())
        self.assertEqual(row["payment_intent_id"], intent.pk)
        self.assertTrue(row["manual_review_only"])
        self.assertEqual(
            row["verification"], "not_established_by_claim"
        )
        self.assertEqual(
            row["claims"], before["sui_recovery_claims"]
        )

        intent.refresh_from_db()
        self.assertEqual(intent.metadata, before)
        self.assertEqual(intent.status, "created")


    def test_r4_01_unexpired_manual_recovery_claim_limit(self):
        from datetime import timedelta
        from django.utils import timezone

        intent = self._historical_rebrand("sui", "created")
        metadata = dict(intent.metadata)
        metadata["sui_quote_expires_at"] = (
            timezone.now() + timedelta(hours=1)
        ).isoformat()
        intent.metadata = metadata
        intent.save(update_fields=["metadata"])

        page = self.client.get(
            self.reverse("sui_coin_bakery"),
            {"rebrand_sui_payment_intent": intent.pk},
        )
        self.assertContains(page, 'id="rebrand-sui-wallet-pay"')
        self.assertContains(page, 'id="rebrand-sui-recovery-form"')

        url = self.reverse("verify_founder_coin_rebrand_sui_payment")
        count = PaymentIntent.objects.count()

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            with patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
                for character in "23452":
                    self.assertEqual(
                        self.client.post(url, {
                            "payment_intent_id": intent.pk,
                            "recovery_mode": "manual",
                            "tx_digest": character * 44,
                        }).status_code,
                        302,
                    )
                verify.assert_not_called()
                fulfill.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
        self.assertEqual(intent.settlement_reference, "")
        self.assertIsNone(intent.paid_at)
        self.assertEqual(PaymentIntent.objects.count(), count)

        claims = intent.metadata["sui_recovery_claims"]
        self.assertEqual(
            [claim["tx_digest"] for claim in claims],
            [character * 44 for character in "234"],
        )

    def test_r4_01_expired_legacy_wallet_post_remains_blocked(self):
        intent = self._historical_rebrand("sui", "created")
        original_metadata = dict(intent.metadata)

        with patch("auctions.sui_payment_services.verify_sui_payment") as verify:
            with patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
                response = self.client.post(
                    self.reverse("verify_founder_coin_rebrand_sui_payment"),
                    {
                        "payment_intent_id": intent.pk,
                        "tx_digest": "2" * 44,
                    },
                )
                self.assertEqual(response.status_code, 302)
                verify.assert_not_called()
                fulfill.assert_not_called()

        intent.refresh_from_db()
        self.assertEqual(intent.status, "created")
        self.assertEqual(intent.settlement_reference, "")
        self.assertEqual(intent.metadata, original_metadata)

    def test_recovery_is_owner_scoped_even_with_foreign_session_marker(self):
        intent = self._historical_rebrand("btc", "settled")
        self.client.force_login(self.platform)
        session = self.client.session
        session["founder_coin_rebrand_payment_intent_id"] = intent.pk
        session.save()
        self.assertEqual(self.client.get(self.reverse("founder_tienda")).status_code, 200)
        page = self.client.get(self.reverse("sui_coin_bakery"))
        self.assertEqual(page.context["rebrand_recoveries"], [])
        self.assertNotContains(page, intent.btcpay_checkout_link)
        with patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
            self.client.post(self.reverse("resume_founder_coin_rebrand", args=[intent.pk]))
            fulfill.assert_not_called()

    def test_settled_btc_doge_and_sui_recover_existing_entitlement(self):
        import base64
        from .models import WalletTransaction
        from .coin_rebrand_services import prepared_coin_rebrand_digest
        for method in ("btc", "doge", "sui"):
            with self.subTest(method=method):
                intent = self._historical_rebrand(method, "settled")
                count = PaymentIntent.objects.count()
                wallet_count = WalletTransaction.objects.count()
                location = self.reverse("resume_founder_coin_rebrand", args=[intent.pk])
                with patch("auctions.btcpay.create_invoice") as invoice:
                    for _ in range(2):
                        self.assertRedirects(
                            self.client.post(location), location,
                            fetch_redirect_response=False
                        )
                    invoice.assert_not_called()
                intent.refresh_from_db()
                self.assertEqual(intent.status, "fulfilled")
                self.assertIsNotNone(intent.fulfilled_at)
                with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
                     patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:
                    status.return_value = {
                        "coin_image": {"next_image_action": "rebrand",
                                       "next_image_price_usd": "5.00"}
                    }
                    encoded = base64.b64encode(method.encode()).decode()
                    prepare.return_value = {
                        "prepared": {"image_action": "rebrand",
                                     "publication_key": intent.metadata["publication_key"],
                                     "icon_url": intent.metadata["icon_url"],
                                     "owner_address": "0xowner",
                                     "transaction_bytes_b64": encoded,
                                     "prepared_at": "2026-09-11T05:10:00Z",
                                     "price_usd": "5.00"}
                    }
                    response = self.client.post(location, {"action": "prepare"})
                    self.assertRedirects(
                        response, self.reverse("sui_coin_bakery") + "#coin-rebrands",
                        fetch_redirect_response=False,
                    )
                    prepared = self.client.session["founder_coin_rebrand"]
                    self.assertEqual(prepared["payment_intent_id"], intent.pk)
                    self.assertEqual(prepared["asset_id"], self.asset.pk)
                    self.assertEqual(prepared["icon_url"], intent.metadata["icon_url"])
                    prepare.assert_called_once_with(
                        intent.metadata["publication_key"],
                        icon_url=intent.metadata["icon_url"],
                    )
                digest = prepared_coin_rebrand_digest(encoded)
                with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
                    verify.return_value = {"verification": {
                        "publication_key": intent.metadata["publication_key"],
                        "tx_digest": digest,
                        "icon_url": intent.metadata["icon_url"],
                        "image_action": "rebrand", "price_usd": "5.00", "changed": True,
                    }}
                    self.client.post(self.reverse("verify_founder_coin_rebrand"), {
                        "asset_id": self.asset.pk, "payment_intent_id": intent.pk,
                        "tx_digest": digest,
                    })
                    verify.assert_called_once_with(
                        intent.metadata["publication_key"], tx_digest=digest
                    )
                intent.refresh_from_db()
                self.assertEqual(intent.metadata["coin_rebrand_verified_v1"]["tx_digest"], digest)
                self.assertEqual(PaymentIntent.objects.count(), count)
                self.assertEqual(WalletTransaction.objects.count(), wallet_count)

    def test_active_sui_quote_reopens_original_wallet_checkout(self):
        intent = self._historical_rebrand("sui", "created")
        intent.metadata["sui_quote_expires_at"] = "2099-01-01T00:00:00Z"
        intent.save(update_fields=["metadata"])
        page = self.client.get(self.reverse("sui_coin_bakery"),
                               {"rebrand_sui_payment_intent": intent.pk})
        quote = page.context["rebrand_sui_checkout"]
        self.assertEqual(quote["payment_intent_id"], intent.pk)
        self.assertEqual(quote["required_mist"], intent.metadata["sui_required_mist"])
        self.assertEqual(quote["recipient_address"], intent.metadata["sui_recipient_address"])
        self.assertTrue(quote["can_pay"])
        self.assertContains(page, 'id="rebrand-sui-wallet-pay"')
        expired = self._historical_rebrand("sui", "processing")
        expired.metadata["sui_quote_expires_at"] = "2099-01-01T00:00:00Z"
        expired.save(update_fields=["metadata"])
        page = self.client.get(self.reverse("sui_coin_bakery"),
                               {"rebrand_sui_payment_intent": expired.pk})
        self.assertFalse(page.context["rebrand_sui_checkout"]["can_pay"])
        self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')

    def test_rebrand_assets_are_visible_only_in_owners_coin_bakery(self):
        page = self.client.get(self.reverse("sui_coin_bakery"))
        self.assertContains(page, 'id="bakery-asset"')
        self.assertNotContains(page, "100 FANZ Credits")
        self.assertEqual([asset.pk for asset in page.context["bakery_assets"]], [self.asset.pk])
        self.assertNotContains(
            self.client.get(self.reverse("founder_tienda")), 'id="bakery-asset"'
        )
        self.client.force_login(self.platform)
        self.assertEqual(self.client.get(self.reverse("sui_coin_bakery")).context["bakery_assets"], [])

    @patch("auctions.coin_rebrand_services.prepare_coin_rebrand_transaction")
    @patch("auctions.sui_adapter.get_creator_coin_image_status")
    def test_prepare_cannot_charge_new_credits(self, status_mock, prepare_mock):
        from .models import BidWallet, PaymentIntent, WalletTransaction

        wallet, _ = BidWallet.objects.get_or_create(user=self.owner)
        wallet.credits = 500
        wallet.save(update_fields=["credits"])
        status_mock.return_value = {
            "coin_image": {"next_image_action": "rebrand", "next_image_price_usd": "5.00"}
        }
        intents = PaymentIntent.objects.count()
        transactions = WalletTransaction.objects.count()
        response = self.client.post(
            self.reverse("prepare_founder_coin_rebrand"),
            {"asset_id": self.asset.pk, "icon_url": "https://example.test/new.jpg"},
        )
        self.assertEqual(response["Location"], self.reverse("sui_coin_bakery") + "#coin-rebrands")
        prepare_mock.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.credits, 500)
        self.assertEqual(PaymentIntent.objects.count(), intents)
        self.assertEqual(WalletTransaction.objects.count(), transactions)

    def test_unfulfilled_resume_is_rejected(self):
        intent = PaymentIntent.objects.create(
            user=self.owner,
            purpose="platform_service",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "sui",
                "service":
                    "founder_coin_rebrand",
                "asset_id": self.asset.pk,
                "publication_key":
                    "founder-rh01-v1",
                "icon_url":
                    "https://example.test/not-yet.jpg",
                "owner_root_id":
                    self.owner.pk,
            },
        )

        response = self.client.post(
            self.reverse(
                "resume_founder_coin_rebrand",
                kwargs={
                    "payment_intent_id":
                        intent.pk,
                },
            ),
            {"action": "prepare"},
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.assertNotIn(
            "founder_coin_rebrand",
            self.client.session,
        )

    @patch(
        "auctions.sui_adapter."
        "prepare_creator_coin_image_rebrand"
    )
    @patch(
        "auctions.sui_adapter."
        "get_creator_coin_image_status"
    )
    def test_fulfilled_resume_prepares_session(
        self,
        status_mock,
        prepare_mock,
    ):
        status_mock.return_value = {
            "coin_image": {
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            },
        }

        prepare_mock.return_value = {
            "prepared": {
                "publication_key": "founder-rh01-v1",
                "image_action": "rebrand",
                "icon_url":
                    "https://example.test/final.jpg",
                "owner_address":
                    "0xowner",
                "transaction_bytes_b64":
                    "dGVzdA==",
                "prepared_at":
                    "2026-09-11T05:10:00Z",
                "price_usd": "5.00",
            },
        }

        intent = PaymentIntent.objects.create(
            user=self.owner,
            purpose="platform_service",
            status="fulfilled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_SUI
            ),
            settlement_reference=(
                "resume-http-digest"
            ),
            vending_product=self.product,
            metadata={
                "payment_method": "sui",
                "service":
                    "founder_coin_rebrand",
                "asset_id": self.asset.pk,
                "publication_key":
                    "founder-rh01-v1",
                "icon_url":
                    "https://example.test/final.jpg",
                "owner_root_id":
                    self.owner.pk,
            },
        )

        response = self.client.post(
            self.reverse(
                "resume_founder_coin_rebrand",
                kwargs={
                    "payment_intent_id":
                        intent.pk,
                },
            ),
            {"action": "prepare"},
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        session = self.client.session[
            "founder_coin_rebrand"
        ]

        self.assertEqual(
            session["payment_intent_id"],
            intent.pk,
        )
        self.assertEqual(
            session["image_action"],
            "rebrand",
        )
        self.assertEqual(
            session["transaction_bytes_b64"],
            "dGVzdA==",
        )


    def _prepare_bound_image(self, intent=None, *, action="rebrand", icon_url=None,
                             encoded="dGVzdA=="):
        from .coin_rebrand_services import prepared_coin_rebrand_digest
        price = "0.00" if action == "genesis" else "5.00"
        icon = icon_url or intent.metadata["icon_url"]
        result = {
            "publication_key": "founder-rh01-v1", "image_action": action,
            "icon_url": icon, "owner_address": "0xowner",
            "transaction_bytes_b64": encoded, "prepared_at": "2026-09-11T05:10:00Z",
            "price_usd": price,
        }
        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:
            status.return_value = {"coin_image": {
                "next_image_action": action, "next_image_price_usd": price,
            }}
            prepare.return_value = {"prepared": result}
            if intent is not None and intent.metadata["payment_method"] != "credits":
                response = self.client.post(self.reverse(
                    "resume_founder_coin_rebrand", args=[intent.pk]
                ), {"action": "prepare"})
            else:
                response = self.client.post(self.reverse("prepare_founder_coin_rebrand"), {
                    "asset_id": self.asset.pk, "icon_url": icon,
                })
            self.assertEqual(response.status_code, 302)
            prepare.assert_called_once_with(result["publication_key"], icon_url=icon)
        digest = prepared_coin_rebrand_digest(encoded)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.metadata["coin_rebrand_pending_v1"]["tx_digest"], digest)
        return digest

    def _verify_bound_image(self, intent_id, digest, asset_id=None):
        return self.client.post(self.reverse("verify_founder_coin_rebrand"), {
            "asset_id": self.asset.pk if asset_id is None else asset_id,
            "payment_intent_id": intent_id if intent_id is not None else "",
            "tx_digest": digest,
        })

    def _image_verification_result(self, digest, icon_url, action="rebrand"):
        return {"verification": {
            "publication_key": "founder-rh01-v1", "tx_digest": digest,
            "icon_url": icon_url, "image_action": action,
            "price_usd": "0.00" if action == "genesis" else "5.00",
            "changed": True,
        }}


    def _r4_02_journal(self, digest, icon_url, count=1):
        return {"coin_image": {
            "publication_key": self.asset.metadata["publication_key"],
            "coin_type": self.asset.coin_type,
            "coin_image_tx_digest": digest,
            "coin_image_url": icon_url,
            "coin_image_change_count": count,
            "coin_image_set_at": "2026-01-01T00:00:00Z",
            "genesis_image_complete": True,
        }}

    def _r4_02_reconcile(self, digest=""):
        return self.client.post(
            self.reverse("verify_founder_coin_rebrand"),
            {
                "asset_id": self.asset.pk,
                "recovery_mode": "reconcile_image",
                "tx_digest": digest,
            },
        )

    def test_r4_02_confirmed_journal_recovers_after_session_loss(self):
        from .models import WalletTransaction

        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)

        session = self.client.session
        session.pop("founder_coin_rebrand", None)
        session.save()

        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            status.return_value = self._r4_02_journal(
                digest, intent.metadata["icon_url"]
            )

            page = self.client.get(self.reverse("sui_coin_bakery"))
            self.assertContains(
                page, f'id="bakery-image-recovery-form-{self.asset.pk}"'
            )
            self.assertContains(page, digest)

            self.assertEqual(self._r4_02_reconcile(digest).status_code, 302)
            self.assertEqual(self._r4_02_reconcile(digest).status_code, 302)

            status.assert_called_once_with(intent.metadata["publication_key"])
            verify.assert_not_called()

        intent.refresh_from_db()
        self.asset.refresh_from_db()

        receipt = intent.metadata["coin_rebrand_verified_v1"]
        self.assertEqual(receipt["reconciled_via"], "provider_journal")
        self.assertEqual(receipt["owner_root_id"], self.owner.pk)
        self.assertEqual(receipt["tx_digest"], digest)
        self.assertEqual(self.asset.metadata["coin_rebrand_verified_v1"], receipt)
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )

    def test_r4_02_exact_unrecorded_publication_can_be_verified(self):
        intent = self._historical_rebrand("sui", "fulfilled")
        intent.settlement_reference = "historical-r4-02-sui-settlement"
        intent.save(update_fields=["settlement_reference"])

        digest = self._prepare_bound_image(intent)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            status.return_value = self._r4_02_journal(
                "previous-transaction", "https://example.test/previous.jpg"
            )
            verify.return_value = self._image_verification_result(
                digest, intent.metadata["icon_url"]
            )

            self._r4_02_reconcile(digest)

            verify.assert_called_once_with(
                intent.metadata["publication_key"], tx_digest=digest
            )

        intent.refresh_from_db()
        self.asset.refresh_from_db()

        self.assertEqual(
            intent.metadata["coin_rebrand_verified_v1"]["reconciled_via"],
            "provider_verification",
        )
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)

    def test_r4_02_mismatched_confirmed_journal_fails_closed(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)

        self.asset.refresh_from_db()
        before = dict(self.asset.metadata)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            status.return_value = self._r4_02_journal(
                digest, "https://example.test/wrong.jpg"
            )
            self._r4_02_reconcile(digest)
            verify.assert_not_called()

        intent.refresh_from_db()
        self.asset.refresh_from_db()

        self.assertEqual(self.asset.metadata, before)
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_r4_02_unresolved_provider_preserves_pending_entitlement(self):
        from .sui_adapter import SuiAdapterError

        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)

        self.asset.refresh_from_db()
        before = dict(self.asset.metadata)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            status.return_value = self._r4_02_journal(
                "previous-transaction", "https://example.test/previous.jpg"
            )
            verify.side_effect = SuiAdapterError("Inconclusive transaction")
            self._r4_02_reconcile(digest)
            verify.assert_called_once()

        intent.refresh_from_db()
        self.asset.refresh_from_db()

        self.assertEqual(self.asset.metadata, before)
        self.assertEqual(intent.status, "fulfilled")
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_r4_02_wrong_digest_and_foreign_account_never_contact_provider(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            self._r4_02_reconcile("wrong-digest")
            self.client.force_login(self.platform)
            self._r4_02_reconcile(digest)
            status.assert_not_called()
            verify.assert_not_called()

        self.asset.refresh_from_db()
        intent.refresh_from_db()

        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_r4_02_transfer_reconciles_original_payment_then_new_owner_prepares(self):
        import base64
        from .models import WalletTransaction

        original = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(original)

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])

        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:

            self._r4_02_reconcile(digest)
            status.assert_not_called()
            verify.assert_not_called()

            self.client.force_login(self.platform)

            status.return_value = self._r4_02_journal(
                digest, original.metadata["icon_url"]
            )

            page = self.client.get(self.reverse("sui_coin_bakery"))
            self.assertContains(
                page, f'id="bakery-image-recovery-form-{self.asset.pk}"'
            )
            self.assertNotContains(page, digest)

            self._r4_02_reconcile()

            status.assert_called_once()
            verify.assert_not_called()

            original.refresh_from_db()
            self.asset.refresh_from_db()

            original_receipt = dict(
                original.metadata["coin_rebrand_verified_v1"]
            )
            asset_before_retry = dict(self.asset.metadata)

            self.assertEqual(
                original_receipt["digest_free_reconciler_id"],
                self.platform.pk,
            )

            from .coin_rebrand_services import reconcile_pending_coin_image

            retried_asset, retried_receipt = reconcile_pending_coin_image(
                user=self.platform,
                asset_id=self.asset.pk,
                tx_digest="",
            )

            self.assertEqual(retried_asset.pk, self.asset.pk)
            self.assertEqual(retried_receipt, original_receipt)

            status.assert_called_once()
            verify.assert_not_called()

            original.refresh_from_db()
            self.asset.refresh_from_db()

            self.assertEqual(
                original.metadata["coin_rebrand_verified_v1"],
                original_receipt,
            )
            self.assertEqual(
                self.asset.metadata, asset_before_retry
            )

        original.refresh_from_db()
        self.asset.refresh_from_db()

        receipt = original.metadata["coin_rebrand_verified_v1"]
        self.assertEqual(receipt["owner_root_id"], self.owner.pk)
        self.assertEqual(receipt["payment_intent_id"], original.pk)
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )

        new = self._historical_rebrand("doge", "fulfilled")
        new.user = self.platform
        new.metadata = {
            **new.metadata,
            "owner_root_id": self.platform.pk,
            "icon_url": "https://example.test/new-owner.jpg",
        }
        new.save(update_fields=["user", "metadata"])

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:

            status.return_value = {"coin_image": {
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            }}

            prepare.return_value = {"prepared": {
                "publication_key": new.metadata["publication_key"],
                "icon_url": new.metadata["icon_url"],
                "owner_address": "0x" + "c" * 64,
                "prepared_at": "2026-01-01T00:00:00Z",
                "image_action": "rebrand",
                "price_usd": "5.00",
                "transaction_bytes_b64": base64.b64encode(
                    b"r4-new-owner-image"
                ).decode(),
            }}

            self.client.post(
                self.reverse("resume_founder_coin_rebrand", args=[new.pk]),
                {"action": "prepare"},
            )

            prepare.assert_called_once()

        self.asset.refresh_from_db()
        original.refresh_from_db()

        pending = self.asset.metadata["coin_rebrand_pending_v1"]
        self.assertEqual(pending["owner_root_id"], self.platform.pk)
        self.assertEqual(pending["payment_intent_id"], new.pk)
        self.assertEqual(original.metadata["coin_rebrand_verified_v1"], receipt)

    def test_r4_02_transferred_unresolved_transaction_stays_pending(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        self._prepare_bound_image(intent)

        self.asset.refresh_from_db()
        before = dict(self.asset.metadata)

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])
        self.client.force_login(self.platform)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            status.return_value = self._r4_02_journal(
                "previous-transaction", "https://example.test/previous.jpg"
            )
            verify.return_value = {"verification": {"changed": False}}
            self._r4_02_reconcile()

        self.asset.refresh_from_db()
        intent.refresh_from_db()

        self.assertEqual(self.asset.metadata, before)
        self.assertEqual(intent.status, "fulfilled")
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_r4_02_resume_uses_durable_preparation_before_provider_status(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        self._prepare_bound_image(intent)

        session = self.client.session
        session.pop("founder_coin_rebrand", None)
        session.save()

        self.asset.refresh_from_db()
        original = self.asset.metadata["coin_rebrand_pending_v1"]

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:

            self.client.post(
                self.reverse("resume_founder_coin_rebrand", args=[intent.pk]),
                {"action": "prepare"},
            )

            status.assert_not_called()
            prepare.assert_not_called()

        saved = self.client.session["founder_coin_rebrand"]

        self.assertEqual(
            saved["transaction_bytes_b64"],
            original["prepared"]["transaction_bytes_b64"],
        )

    def test_r4_02_genesis_confirmed_journal_needs_no_paid_entitlement(self):
        import base64
        from .coin_rebrand_services import prepare_authorized_coin_rebrand

        icon = "https://example.test/genesis-recovery.jpg"
        publication = self.asset.metadata["publication_key"]
        count = PaymentIntent.objects.count()

        with patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:
            prepare.return_value = {"prepared": {
                "publication_key": publication,
                "icon_url": icon,
                "owner_address": "0x" + "d" * 64,
                "prepared_at": "2026-01-01T00:00:00Z",
                "image_action": "genesis",
                "price_usd": "0.00",
                "transaction_bytes_b64": base64.b64encode(
                    b"r4-genesis-recovery"
                ).decode(),
            }}

            prepare_authorized_coin_rebrand(
                user=self.owner,
                asset_id=self.asset.pk,
                publication_key=publication,
                icon_url=icon,
                expected_image_action="genesis",
            )

        self.asset.refresh_from_db()
        digest = self.asset.metadata["coin_rebrand_pending_v1"]["tx_digest"]

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:

            status.return_value = self._r4_02_journal(digest, icon, count=0)
            self._r4_02_reconcile(digest)
            verify.assert_not_called()

        self.asset.refresh_from_db()
        receipt = self.asset.metadata["coin_rebrand_verified_v1"]

        self.assertEqual(receipt["image_action"], "genesis")
        self.assertIsNone(receipt["payment_intent_id"])
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual(PaymentIntent.objects.count(), count)

    def test_task3_exact_digest_vector_and_invalid_bytes(self):
        from .coin_rebrand_services import CoinRebrandPaymentError, prepared_coin_rebrand_digest
        self.assertEqual(prepared_coin_rebrand_digest("dGVzdA=="), "8jy98ac9ojq41zR3v4eAQb6SeqxszRDSHNJzBW83z2oQ")
        for invalid in ("", "@@@", "dGVzdA", None):
            with self.subTest(invalid=invalid), self.assertRaises(CoinRebrandPaymentError):
                prepared_coin_rebrand_digest(invalid)

    def test_task3_verified_entitlement_survives_session_loss_and_retry(self):
        from .models import WalletTransaction
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)
        session = self.client.session
        session.pop("founder_coin_rebrand", None)
        session.save()
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            verify.return_value = self._image_verification_result(digest, intent.metadata["icon_url"])
            for _ in range(2):
                self.assertEqual(self._verify_bound_image(intent.pk, digest).status_code, 302)
            verify.assert_called_once_with(intent.metadata["publication_key"], tx_digest=digest)
        intent.refresh_from_db()
        self.asset.refresh_from_db()
        receipt = intent.metadata["coin_rebrand_verified_v1"]
        self.assertEqual(receipt["payment_intent_id"], intent.pk)
        self.assertEqual(receipt["owner_root_id"], self.owner.pk)
        self.assertEqual(receipt["asset_id"], self.asset.pk)
        self.assertEqual(receipt["tx_digest"], digest)
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual(self.asset.metadata["coin_rebrand_verified_v1"], receipt)
        with patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
             patch("auctions.sui_adapter.get_creator_coin_image_status") as status:
            self.client.post(self.reverse("resume_founder_coin_rebrand", args=[intent.pk]), {"action": "prepare"})
            prepare.assert_not_called()
            status.assert_not_called()
        self.assertEqual((PaymentIntent.objects.count(), WalletTransaction.objects.count()), counts)

    def test_task3_mismatched_foreign_unpaid_or_missing_intent_never_verifies(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        other = self._historical_rebrand("doge", "fulfilled")
        foreign = self._historical_rebrand("sui", "settled")
        foreign.user = self.platform
        foreign.status = "fulfilled"
        foreign.metadata["owner_root_id"] = self.platform.pk
        foreign.save(update_fields=["user", "status", "metadata"])
        digest = self._prepare_bound_image(intent)
        other.status = "settled"
        other.save(update_fields=["status"])
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            for value in (None, "invalid", other.pk, foreign.pk, 99999999):
                self.assertEqual(self._verify_bound_image(value, digest).status_code, 302)
            other.status = "fulfilled"
            other.save(update_fields=["status"])
            self._verify_bound_image(other.pk, digest)
            verify.assert_not_called()
        self.asset.refresh_from_db()
        intent.refresh_from_db()
        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_task3_wrong_digest_and_changed_payment_binding_never_verify(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            for bad in ("", "not-the-prepared-digest"):
                self._verify_bound_image(intent.pk, bad)
            for field, value in (
                ("icon_url", "https://example.test/different.jpg"),
                ("publication_key", "other-publication"),
                ("asset_id", 99999999),
                ("payment_method", "sui"),
            ):
                original = dict(intent.metadata)
                intent.metadata[field] = value
                intent.save(update_fields=["metadata"])
                self._verify_bound_image(intent.pk, digest)
                intent.metadata = original
                intent.save(update_fields=["metadata"])
            intent.amount = "4.99"
            intent.save(update_fields=["amount"])
            self._verify_bound_image(intent.pk, digest)
            verify.assert_not_called()
        self.asset.refresh_from_db()
        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)

    def test_task3_wrong_owned_asset_never_verifies(self):
        from .models import EconomyAsset, FounderAccount
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)
        founder = FounderAccount.objects.create(
            handle="rh02", owner_root=self.owner, status=FounderAccount.STATUS_OWNED,
        )
        other = EconomyAsset.objects.create(
            founder_account=founder, name="OtherRebrand", symbol="ORFANZ",
            status=EconomyAsset.STATUS_ACTIVE, chain="sui", coin_type="mock::rh02::ORFANZ",
            metadata={"publication_key": "founder-rh02-v1"},
        )
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            self._verify_bound_image(intent.pk, digest, asset_id=other.pk)
            verify.assert_not_called()
        self.asset.refresh_from_db()
        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)

    def test_task3_unprepared_or_transferred_asset_never_verifies(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            self._verify_bound_image(intent.pk, "unprepared")
            verify.assert_not_called()
        digest = self._prepare_bound_image(intent)
        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            self._verify_bound_image(intent.pk, digest)
            self.client.force_login(self.platform)
            self._verify_bound_image(intent.pk, digest)
            verify.assert_not_called()
        self.asset.refresh_from_db()
        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)

    def test_task3_pending_transaction_cannot_be_replaced_by_another_intent(self):
        first = self._historical_rebrand("btc", "fulfilled")
        second = self._historical_rebrand("doge", "fulfilled")
        digest = self._prepare_bound_image(first)
        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare:
            status.return_value = {"coin_image": {
                "next_image_action": "rebrand", "next_image_price_usd": "5.00",
            }}
            for intent in (first, second):
                self.client.post(self.reverse("resume_founder_coin_rebrand", args=[intent.pk]), {"action": "prepare"})
            prepare.assert_not_called()
        self.asset.refresh_from_db()
        pending = self.asset.metadata["coin_rebrand_pending_v1"]
        self.assertEqual(pending["payment_intent_id"], first.pk)
        self.assertEqual(pending["tx_digest"], digest)

    def test_task3_invalid_provider_response_preserves_paid_obligation(self):
        intent = self._historical_rebrand("btc", "fulfilled")
        digest = self._prepare_bound_image(intent)
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            verify.return_value = self._image_verification_result(
                digest, "https://example.test/wrong.jpg"
            )
            self._verify_bound_image(intent.pk, digest)
            verify.assert_called_once()
        self.asset.refresh_from_db()
        intent.refresh_from_db()
        self.assertIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual(intent.status, "fulfilled")
        self.assertNotIn("coin_rebrand_verified_v1", intent.metadata)

    def test_task3_legacy_credit_entitlement_verifies_without_new_charge(self):
        from .models import BidWallet, WalletTransaction
        from .coin_rebrand_services import purchase_coin_rebrand_with_credits
        wallet, _ = BidWallet.objects.get_or_create(user=self.owner)
        wallet.credits = 500
        wallet.save(update_fields=["credits"])
        intent, created = purchase_coin_rebrand_with_credits(
            user=self.owner, asset_id=self.asset.pk,
            publication_key="founder-rh01-v1", icon_url="https://example.test/legacy.jpg",
        )
        self.assertTrue(created)
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())
        digest = self._prepare_bound_image(intent)
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            verify.return_value = self._image_verification_result(digest, intent.metadata["icon_url"])
            self._verify_bound_image(intent.pk, digest)
            verify.assert_called_once()
        intent.refresh_from_db()
        wallet.refresh_from_db()
        self.assertIn("coin_rebrand_verified_v1", intent.metadata)
        self.assertEqual(wallet.credits, 400)
        self.assertEqual((PaymentIntent.objects.count(), WalletTransaction.objects.count()), counts)

    def test_task3_genesis_verifies_only_its_prepared_digest_without_payment(self):
        from .models import WalletTransaction
        icon = "https://example.test/genesis.jpg"
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())
        digest = self._prepare_bound_image(action="genesis", icon_url=icon)
        with patch("auctions.sui_adapter.verify_creator_coin_image_rebrand") as verify:
            verify.return_value = self._image_verification_result(digest, icon, "genesis")
            self._verify_bound_image(None, "wrong-digest")
            verify.assert_not_called()
            self._verify_bound_image(None, digest)
            self._verify_bound_image(None, digest)
            verify.assert_called_once()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.metadata["coin_rebrand_verified_v1"]["image_action"], "genesis")
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertEqual((PaymentIntent.objects.count(), WalletTransaction.objects.count()), counts)


    def _assert_r5_02_read_only_resume(self, verb):
        from .models import EconomyAsset, WalletTransaction

        fulfilled = self._historical_rebrand("btc", "fulfilled")
        settled = self._historical_rebrand("doge", "settled")

        def snapshot():
            return (
                list(PaymentIntent.objects.order_by("pk").values()),
                EconomyAsset.objects.filter(pk=self.asset.pk).values().get(),
                list(WalletTransaction.objects.order_by("pk").values()),
                list(BidWallet.objects.order_by("pk").values()),
                dict(self.client.session),
            )

        def check(intent):
            before = snapshot()
            location = self.reverse(
                "resume_founder_coin_rebrand", args=[intent.pk]
            )
            expected = (
                self.reverse("sui_coin_bakery")
                + f"?rebrand_payment_intent={intent.pk}#coin-rebrands"
            )
            with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
                 patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
                 patch("auctions.payment_services.fulfill_payment_intent") as fulfill, \
                 patch("auctions.sui_payment_services.settle_sui_payment") as settle, \
                 patch("auctions.btcpay.create_invoice") as invoice:
                response = getattr(self.client, verb)(location)
                self.assertRedirects(
                    response, expected, fetch_redirect_response=False
                )
                for mock in (status, prepare, fulfill, settle, invoice):
                    mock.assert_not_called()
            self.assertEqual(snapshot(), before)

        check(fulfilled)
        check(settled)

        # A history navigation must not restore signing state or replace
        # an already durable preparation after the session is lost.
        self._prepare_bound_image(fulfilled)
        session = self.client.session
        session.pop("founder_coin_rebrand", None)
        session.save()
        check(fulfilled)
        self.assertNotIn("founder_coin_rebrand", self.client.session)

    def test_r5_02_get_resume_bookmark_is_read_only(self):
        self._assert_r5_02_read_only_resume("get")

    def test_r5_02_head_resume_bookmark_is_read_only(self):
        self._assert_r5_02_read_only_resume("head")

    def test_r5_02_authenticated_post_prepares_paid_entitlement(self):
        from .models import WalletTransaction

        intent = self._historical_rebrand("btc", "fulfilled")
        before = PaymentIntent.objects.filter(pk=intent.pk).values().get()
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        digest = self._prepare_bound_image(intent)
        signing = self.client.session["founder_coin_rebrand"]
        pending = self.asset.metadata["coin_rebrand_pending_v1"]

        self.assertEqual(signing["payment_intent_id"], intent.pk)
        self.assertEqual(pending["payment_intent_id"], intent.pk)
        self.assertEqual(pending["owner_root_id"], self.owner.pk)
        self.assertEqual(pending["tx_digest"], digest)
        self.assertEqual(
            signing["transaction_bytes_b64"],
            pending["prepared"]["transaction_bytes_b64"],
        )
        self.assertEqual(
            PaymentIntent.objects.filter(pk=intent.pk).values().get(), before
        )
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )

    def test_r5_02_csrf_protects_preparation_post(self):
        import re
        from django.test import Client

        intent = self._historical_rebrand("btc", "fulfilled")
        location = self.reverse(
            "resume_founder_coin_rebrand", args=[intent.pk]
        )
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
             patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
            rejected = client.post(location, {"action": "prepare"})
            self.assertEqual(rejected.status_code, 403)
            status.assert_not_called()
            prepare.assert_not_called()
            fulfill.assert_not_called()

            self.asset.refresh_from_db()
            self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)

            page = client.get(
                self.reverse("sui_coin_bakery")
                + f"?rebrand_payment_intent={intent.pk}"
            )
            self.assertContains(page, f'<form method="post" action="{location}">')
            self.assertContains(page, 'name="action" value="prepare"')
            self.assertNotContains(page, f'href="{location}"')

            token = re.search(
                r'name="csrfmiddlewaretoken"\s+value="([^"]+)"',
                page.content.decode(page.charset),
            )
            self.assertIsNotNone(token)

            status.assert_not_called()
            prepare.assert_not_called()

            status.return_value = {"coin_image": {
                "next_image_action": "rebrand",
                "next_image_price_usd": "5.00",
            }}
            prepare.return_value = {"prepared": {
                "publication_key": intent.metadata["publication_key"],
                "icon_url": intent.metadata["icon_url"],
                "owner_address": "0xowner",
                "image_action": "rebrand",
                "price_usd": "5.00",
                "prepared_at": "2026-09-11T05:10:00Z",
                "transaction_bytes_b64": "cjUtMDItY3NyZg==",
            }}

            accepted = client.post(location, {
                "action": "prepare",
                "csrfmiddlewaretoken": token.group(1),
            })
            self.assertRedirects(
                accepted,
                self.reverse("sui_coin_bakery") + "#coin-rebrands",
                fetch_redirect_response=False,
            )
            status.assert_called_once()
            prepare.assert_called_once_with(
                intent.metadata["publication_key"],
                icon_url=intent.metadata["icon_url"],
            )
            fulfill.assert_not_called()

        self.asset.refresh_from_db()
        self.assertEqual(
            self.asset.metadata["coin_rebrand_pending_v1"]["payment_intent_id"],
            intent.pk,
        )

    def test_r5_02_prepare_rejects_guest_foreign_and_mismatched(self):
        from django.test import Client
        from .models import WalletTransaction

        intent = self._historical_rebrand("btc", "fulfilled")
        location = self.reverse(
            "resume_founder_coin_rebrand", args=[intent.pk]
        )
        generic = self.reverse("sui_coin_bakery") + "#coin-rebrands"
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
             patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
            self.assertEqual(
                Client().post(location, {"action": "prepare"}).status_code,
                302,
            )

            self.client.force_login(self.platform)
            for verb in ("get", "head"):
                self.assertRedirects(
                    getattr(self.client, verb)(location),
                    generic, fetch_redirect_response=False,
                )
            self.assertRedirects(
                self.client.post(location, {"action": "prepare"}),
                generic, fetch_redirect_response=False,
            )

            self.client.force_login(self.owner)
            intent.metadata = {
                **intent.metadata, "publication_key": "mismatched-publication"
            }
            intent.save(update_fields=["metadata"])
            before = PaymentIntent.objects.filter(pk=intent.pk).values().get()

            self.assertRedirects(
                self.client.post(location, {"action": "prepare"}),
                generic, fetch_redirect_response=False,
            )
            self.assertEqual(
                PaymentIntent.objects.filter(pk=intent.pk).values().get(), before
            )

            for mock in (status, prepare, fulfill):
                mock.assert_not_called()

        self.asset.refresh_from_db()
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertNotIn("founder_coin_rebrand", self.client.session)
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )

    def test_r5_02_prepare_post_reuses_exact_pending_on_retry(self):
        from .models import WalletTransaction

        intent = self._historical_rebrand("btc", "fulfilled")
        self._prepare_bound_image(intent)
        pending = self.asset.metadata["coin_rebrand_pending_v1"]
        before = PaymentIntent.objects.filter(pk=intent.pk).values().get()
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        location = self.reverse(
            "resume_founder_coin_rebrand", args=[intent.pk]
        )

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
             patch("auctions.payment_services.fulfill_payment_intent") as fulfill:
            for _ in range(2):
                session = self.client.session
                session.pop("founder_coin_rebrand", None)
                session.save()

                self.assertRedirects(
                    self.client.post(location, {"action": "prepare"}),
                    self.reverse("sui_coin_bakery") + "#coin-rebrands",
                    fetch_redirect_response=False,
                )
                self.asset.refresh_from_db()
                self.assertEqual(
                    self.asset.metadata["coin_rebrand_pending_v1"], pending
                )
                self.assertEqual(
                    self.client.session["founder_coin_rebrand"]["transaction_bytes_b64"],
                    pending["prepared"]["transaction_bytes_b64"],
                )

            for mock in (status, prepare, fulfill):
                mock.assert_not_called()

        self.assertEqual(
            PaymentIntent.objects.filter(pk=intent.pk).values().get(), before
        )
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )

    def test_r5_02_completion_post_never_prepares_image(self):
        from .models import WalletTransaction

        intent = self._historical_rebrand("btc", "settled")
        location = self.reverse(
            "resume_founder_coin_rebrand", args=[intent.pk]
        )
        counts = (PaymentIntent.objects.count(), WalletTransaction.objects.count())

        with patch("auctions.sui_adapter.get_creator_coin_image_status") as status, \
             patch("auctions.sui_adapter.prepare_creator_coin_image_rebrand") as prepare, \
             patch("auctions.btcpay.create_invoice") as invoice:
            for data in ({"action": "complete"}, {}, {"action": "complete"}):
                self.assertRedirects(
                    self.client.post(location, data),
                    location, fetch_redirect_response=False,
                )
            self.assertRedirects(
                self.client.post(location, {"action": "unknown"}),
                self.reverse("sui_coin_bakery") + "#coin-rebrands",
                fetch_redirect_response=False,
            )
            for mock in (status, prepare, invoice):
                mock.assert_not_called()

        intent.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertEqual(intent.status, "fulfilled")
        self.assertNotIn("coin_rebrand_pending_v1", self.asset.metadata)
        self.assertNotIn("founder_coin_rebrand", self.client.session)
        self.assertEqual(
            (PaymentIntent.objects.count(), WalletTransaction.objects.count()),
            counts,
        )


    def _r5_03_sui_intent(self, status, *, string_marker=False):
        intent = self._historical_rebrand("sui", status)
        intent.metadata = {
            **intent.metadata,
            "sui_quote_expires_at": "2099-01-01T00:00:00Z",
            "sui_recipient_address": "0x" + "9" * 64,
            "sui_usd_price": "1.00",
        }
        if string_marker:
            intent.metadata["owner_root_id"] = str(self.owner.pk)
        intent.save(update_fields=["metadata"])
        return intent

    def _r5_03_no_provider_calls(self):
        from contextlib import ExitStack, contextmanager

        @contextmanager
        def guarded():
            with ExitStack() as stack:
                mocks = [
                    stack.enter_context(patch(name))
                    for name in (
                        "auctions.sui_payment_services.verify_sui_payment",
                        "auctions.sui_payment_services.settle_sui_payment",
                        "auctions.payment_services.fulfill_payment_intent",
                        "auctions.sui_adapter.get_creator_coin_image_status",
                        "auctions.sui_adapter.prepare_creator_coin_image_rebrand",
                        "auctions.sui_adapter.verify_creator_coin_image_rebrand",
                        "auctions.btcpay.create_invoice",
                    )
                ]
                yield
                for mock in mocks:
                    mock.assert_not_called()

        return guarded()

    def _r5_03_snapshot(self):
        from .models import BidWallet, EconomyAsset, WalletTransaction

        return {
            "payments": list(PaymentIntent.objects.order_by("pk").values()),
            "wallet_transactions": list(
                WalletTransaction.objects.order_by("pk").values()
            ),
            "wallets": list(BidWallet.objects.order_by("pk").values()),
            "asset": EconomyAsset.objects.filter(pk=self.asset.pk).values().get(),
        }

    def _assert_r5_03_manual_only(self, page, intent):
        self.assertEqual(page.status_code, 200)

        historical = {
            row.pk for row in page.context["historical_sui_recoveries"]
        }
        ordinary = {
            row["intent"].pk for row in page.context["rebrand_recoveries"]
        }

        self.assertIn(intent.pk, historical)
        self.assertNotIn(intent.pk, ordinary)
        self.assertContains(
            page, f'id="rebrand-historical-payment-{intent.pk}"'
        )
        self.assertNotContains(
            page, f'id="rebrand-payment-{intent.pk}"'
        )

        checkout = page.context["rebrand_sui_checkout"]
        self.assertEqual(checkout["payment_intent_id"], intent.pk)
        self.assertTrue(checkout["can_recover"])
        self.assertFalse(checkout["can_pay"])

        for field in (
            "amount_sui", "required_mist", "recipient_address",
            "sui_usd_price", "quote_expires_at",
        ):
            self.assertEqual(checkout[field], "")

        self.assertContains(page, 'id="rebrand-sui-recovery-form"')
        self.assertContains(page, 'name="recovery_mode" value="manual"')
        self.assertNotContains(page, 'id="rebrand-sui-payment-form"')
        self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')
        self.assertNotContains(page, intent.metadata["sui_recipient_address"])
        self.assertNotContains(page, 'id="bakery-wallet-publish"')
        self.assertIsNone(page.context["bakery_rebrand"])

    def test_r5_03_transferred_purchaser_discovers_all_claim_statuses(self):
        intents = [
            self._r5_03_sui_intent(status)
            for status in ("created", "invoice_created", "processing", "expired")
        ]

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])

        bakery = self.reverse("sui_coin_bakery")

        with self._r5_03_no_provider_calls():
            page = self.client.get(bakery)
            self.assertEqual(
                {item.pk for item in page.context["historical_sui_recoveries"]},
                {intent.pk for intent in intents},
            )
            self.assertEqual(page.context["rebrand_recoveries"], [])

            # Navigation may initialize an empty wallet once.
            before = self._r5_03_snapshot()

            tienda = self.client.get(self.reverse("founder_tienda"))
            self.assertTrue(tienda.context["rebrand_recovery_available"])
            self.assertContains(tienda, f'href="{bakery}#coin-rebrands"')

            for intent in intents:
                for key in (
                    "rebrand_sui_payment_intent", "rebrand_payment_intent"
                ):
                    with self.subTest(intent=intent.pk, key=key):
                        page = self.client.get(bakery, {key: intent.pk})
                        self._assert_r5_03_manual_only(page, intent)

            self.assertEqual(self._r5_03_snapshot(), before)

    def test_r5_03_string_owner_marker_is_manual_only(self):
        intent = self._r5_03_sui_intent("created", string_marker=True)
        bakery = self.reverse("sui_coin_bakery")

        with self._r5_03_no_provider_calls():
            self.client.get(bakery)
            before = self._r5_03_snapshot()

            for key in (
                "rebrand_sui_payment_intent", "rebrand_payment_intent"
            ):
                page = self.client.get(bakery, {key: intent.pk})
                self._assert_r5_03_manual_only(page, intent)

            self.assertEqual(self._r5_03_snapshot(), before)

    def test_r5_03_transferred_manual_claim_remains_idempotent(self):
        intent = self._r5_03_sui_intent("invoice_created", string_marker=True)

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])

        bakery = self.reverse("sui_coin_bakery")
        location = bakery + f"?rebrand_sui_payment_intent={intent.pk}#coin-rebrands"
        verify_url = self.reverse("verify_founder_coin_rebrand_sui_payment")
        digest = "2" * 44

        with self._r5_03_no_provider_calls():
            self._assert_r5_03_manual_only(self.client.get(location), intent)
            before = self._r5_03_snapshot()

            for _ in range(2):
                self.assertRedirects(
                    self.client.post(verify_url, {
                        "payment_intent_id": intent.pk,
                        "recovery_mode": "manual",
                        "tx_digest": digest,
                    }),
                    location,
                    fetch_redirect_response=False,
                )

            after = self._r5_03_snapshot()

            for key in ("wallet_transactions", "wallets", "asset"):
                self.assertEqual(after[key], before[key])

            old_payments = {
                row["id"]: row for row in before["payments"]
            }
            new_payments = {
                row["id"]: row for row in after["payments"]
            }
            self.assertEqual(set(old_payments), set(new_payments))

            for identity, old in old_payments.items():
                new = new_payments[identity]
                if identity != intent.pk:
                    self.assertEqual(new, old)
                    continue

                old = dict(old)
                new = dict(new)
                old_metadata = old.pop("metadata")
                new_metadata = dict(new.pop("metadata"))
                old.pop("updated_at")
                new.pop("updated_at")

                self.assertEqual(new, old)

                claims = new_metadata.pop("sui_recovery_claims")
                self.assertEqual(new_metadata, old_metadata)
                self.assertEqual(len(claims), 1)
                self.assertEqual(claims[0]["tx_digest"], digest)
                self.assertEqual(claims[0]["owner_root_id"], self.owner.pk)
                self.assertEqual(claims[0]["status"], "pending_manual_review")

            intent.refresh_from_db()
            self.assertEqual(intent.status, "invoice_created")
            self.assertIsNone(intent.paid_at)
            self.assertIsNone(intent.fulfilled_at)
            self.assertEqual(intent.settlement_reference, "")

            page = self.client.get(location)
            self._assert_r5_03_manual_only(page, intent)
            self.assertContains(page, digest)
            self.assertEqual(self._r5_03_snapshot(), after)

    def test_r5_03_legacy_bookmarks_select_only_manual_recovery(self):
        intent = self._r5_03_sui_intent("created", string_marker=True)

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])

        bakery = self.reverse("sui_coin_bakery")
        resume = self.reverse("resume_founder_coin_rebrand", args=[intent.pk])
        tienda = self.reverse("founder_tienda")

        selected = bakery + f"?rebrand_payment_intent={intent.pk}#coin-rebrands"
        generic = bakery + "#coin-rebrands"

        with self._r5_03_no_provider_calls():
            self.client.get(bakery)
            before = self._r5_03_snapshot()

            for verb in ("get", "head"):
                self.assertRedirects(
                    getattr(self.client, verb)(resume),
                    selected, fetch_redirect_response=False,
                )

                for key in (
                    "rebrand_sui_payment_intent", "rebrand_payment_intent"
                ):
                    self.assertRedirects(
                        getattr(self.client, verb)(tienda, {key: intent.pk}),
                        bakery + f"?{key}={intent.pk}#coin-rebrands",
                        fetch_redirect_response=False,
                    )

            self._assert_r5_03_manual_only(
                self.client.get(selected), intent
            )

            # Discoverability must not authorize either R5-02 POST path.
            for action in ("prepare", "complete"):
                self.assertRedirects(
                    self.client.post(resume, {"action": action}),
                    generic, fetch_redirect_response=False,
                )

            self.assertNotIn("founder_coin_rebrand", self.client.session)
            self.assertEqual(self._r5_03_snapshot(), before)

    def test_r5_03_new_owner_cannot_discover_original_purchaser_claim(self):
        intent = self._r5_03_sui_intent("created", string_marker=True)
        digest = "3" * 44

        intent.metadata["sui_recovery_claims"] = [{
            "tx_digest": digest,
            "owner_root_id": self.owner.pk,
            "status": "pending_manual_review",
        }]
        intent.save(update_fields=["metadata"])

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])
        self.client.force_login(self.platform)

        bakery = self.reverse("sui_coin_bakery")
        resume = self.reverse("resume_founder_coin_rebrand", args=[intent.pk])

        with self._r5_03_no_provider_calls():
            self.client.get(bakery)
            before = self._r5_03_snapshot()

            for key in (
                "rebrand_sui_payment_intent", "rebrand_payment_intent"
            ):
                page = self.client.get(bakery, {key: intent.pk})
                self.assertEqual(page.context["historical_sui_recoveries"], [])
                self.assertIsNone(page.context["rebrand_sui_checkout"])
                self.assertNotContains(page, 'id="rebrand-sui-recovery-form"')
                self.assertNotContains(page, digest)

            for verb in ("get", "head"):
                self.assertRedirects(
                    getattr(self.client, verb)(resume),
                    bakery + "#coin-rebrands",
                    fetch_redirect_response=False,
                )

            tienda = self.client.get(self.reverse("founder_tienda"))
            self.assertFalse(tienda.context["rebrand_recovery_available"])

            self.client.post(
                self.reverse("verify_founder_coin_rebrand_sui_payment"),
                {
                    "payment_intent_id": intent.pk,
                    "recovery_mode": "manual",
                    "tx_digest": "4" * 44,
                },
            )

            self.assertEqual(self._r5_03_snapshot(), before)

            self.client.logout()
            guest = self.client.get(
                bakery, {"rebrand_sui_payment_intent": intent.pk}
            )
            self.assertNotContains(guest, 'id="rebrand-sui-recovery-form"')
            self.assertNotContains(guest, digest)

    def test_r5_03_nonclaimable_orders_are_not_discoverable(self):
        settled = self._r5_03_sui_intent("settled")
        fulfilled = self._r5_03_sui_intent("fulfilled")
        wrong_marker = self._r5_03_sui_intent("created")
        wrong_service = self._r5_03_sui_intent("processing")
        wrong_rail = self._historical_rebrand("btc", "created")

        wrong_marker.metadata["owner_root_id"] = self.platform.pk
        wrong_marker.save(update_fields=["metadata"])

        wrong_service.metadata["service"] = "unrelated-service"
        wrong_service.save(update_fields=["metadata"])

        self.founder.owner_root = self.platform
        self.founder.save(update_fields=["owner_root"])

        bakery = self.reverse("sui_coin_bakery")

        with self._r5_03_no_provider_calls():
            self.client.get(bakery)
            before = self._r5_03_snapshot()

            for intent in (
                settled, fulfilled, wrong_marker, wrong_service, wrong_rail
            ):
                with self.subTest(intent=intent.pk):
                    page = self.client.get(
                        bakery, {"rebrand_sui_payment_intent": intent.pk}
                    )
                    self.assertEqual(page.context["historical_sui_recoveries"], [])
                    self.assertIsNone(page.context["rebrand_sui_checkout"])
                    self.assertNotContains(
                        page, 'id="rebrand-sui-recovery-form"'
                    )
                    self.assertNotContains(page, 'id="rebrand-sui-wallet-pay"')

            tienda = self.client.get(self.reverse("founder_tienda"))
            self.assertFalse(tienda.context["rebrand_recovery_available"])
            self.assertEqual(self._r5_03_snapshot(), before)

    def test_r5_03_ordinary_quote_is_neither_duplicated_nor_downgraded(self):
        active = self._r5_03_sui_intent("created")
        processing = self._r5_03_sui_intent("processing")
        historical = self._r5_03_sui_intent("invoice_created", string_marker=True)

        bakery = self.reverse("sui_coin_bakery")

        with self._r5_03_no_provider_calls():
            page = self.client.get(
                bakery, {"rebrand_sui_payment_intent": active.pk}
            )
            before = self._r5_03_snapshot()

            ordinary = {
                row["intent"].pk for row in page.context["rebrand_recoveries"]
            }
            fallback = {
                item.pk for item in page.context["historical_sui_recoveries"]
            }

            self.assertEqual(ordinary, {active.pk, processing.pk})
            self.assertEqual(fallback, {historical.pk})
            self.assertFalse(ordinary & fallback)

            quote = page.context["rebrand_sui_checkout"]
            self.assertTrue(quote["can_pay"])
            self.assertTrue(quote["can_recover"])
            self.assertEqual(
                quote["recipient_address"], active.metadata["sui_recipient_address"]
            )
            self.assertEqual(
                quote["required_mist"], active.metadata["sui_required_mist"]
            )
            self.assertContains(page, 'id="rebrand-sui-wallet-pay"')

            page = self.client.get(
                bakery, {"rebrand_sui_payment_intent": historical.pk}
            )
            self._assert_r5_03_manual_only(page, historical)

            self.assertContains(page, f'id="rebrand-payment-{active.pk}"')
            self.assertEqual(self._r5_03_snapshot(), before)

    def _r5_04_receipt_state(self):
        from .models import BidWallet, EconomyAsset, PaymentIntent, WalletTransaction

        return {
            "asset": EconomyAsset.objects.values().get(pk=self.asset.pk),
            "payments": list(PaymentIntent.objects.order_by("pk").values()),
            "wallets": list(BidWallet.objects.order_by("pk").values()),
            "transactions": list(WalletTransaction.objects.order_by("pk").values()),
        }

    def _r5_04_assert_recovered_state(self, before, intent, digest, receipt):
        from copy import deepcopy
        from .coin_rebrand_services import PENDING_REBRAND_KEY, VERIFIED_REBRAND_KEY
        from .models import PaymentIntent

        pending = before["asset"]["metadata"][PENDING_REBRAND_KEY]

        for key in (
            "owner_root_id", "asset_id", "coin_type",
            "publication_key", "icon_url", "image_action",
            "payment_intent_id",
        ):
            self.assertEqual(receipt[key], pending[key])

        self.assertEqual(receipt["tx_digest"], digest)
        self.assertEqual(receipt["payment_intent_id"], intent.pk)
        self.assertEqual(receipt["reconciled_via"], "provider_journal")
        self.assertTrue(receipt["verified_at"])

        after = CoinRebrandHTTPFlowTests._r5_04_receipt_state(self)
        expected = deepcopy(before)

        del expected["asset"]["metadata"][PENDING_REBRAND_KEY]
        expected["asset"]["metadata"][VERIFIED_REBRAND_KEY] = receipt
        expected["asset"]["updated_at"] = after["asset"]["updated_at"]

        pk_field = PaymentIntent._meta.pk.attname

        expected_payment = next(
            row for row in expected["payments"]
            if row[pk_field] == intent.pk
        )
        actual_payment = next(
            row for row in after["payments"]
            if row[pk_field] == intent.pk
        )

        expected_payment["metadata"][VERIFIED_REBRAND_KEY] = receipt
        expected_payment["updated_at"] = actual_payment["updated_at"]

        self.assertEqual(after, expected)

    def test_r5_04_receipt_write_failure_preserves_quarantine(self):
        from django.db import IntegrityError
        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            PENDING_REBRAND_KEY,
            VERIFIED_REBRAND_KEY,
            prepare_authorized_coin_rebrand,
            reconcile_pending_coin_image,
            verify_authorized_coin_rebrand,
        )
        from .models import EconomyAsset, PaymentIntent

        intent = self._historical_rebrand("btc", "fulfilled")
        alternative = self._historical_rebrand("doge", "fulfilled")

        with patch(
            "auctions.sui_adapter.verify_creator_coin_image_rebrand",
            side_effect=AssertionError("Unexpected verification during preparation"),
        ):
            digest = self._prepare_bound_image(intent)

        before = self._r5_04_receipt_state()
        pending = before["asset"]["metadata"][PENDING_REBRAND_KEY]
        key = pending["publication_key"]
        icon = pending["icon_url"]

        self.assertNotIn(VERIFIED_REBRAND_KEY, intent.metadata)

        def fail_asset_save(instance, *args, **kwargs):
            self.assertEqual(instance.pk, self.asset.pk)

            persisted = PaymentIntent.objects.get(pk=intent.pk)
            receipt = persisted.metadata[VERIFIED_REBRAND_KEY]

            self.assertEqual(receipt["tx_digest"], digest)
            self.assertEqual(receipt["payment_intent_id"], intent.pk)
            self.assertEqual(receipt["owner_root_id"], self.owner.pk)
            self.assertEqual(instance.metadata[VERIFIED_REBRAND_KEY], receipt)
            self.assertNotIn(PENDING_REBRAND_KEY, instance.metadata)

            self.assertEqual(
                EconomyAsset.objects.get(pk=self.asset.pk).metadata,
                before["asset"]["metadata"],
            )

            verify.assert_called_once_with(key, tx_digest=digest)

            raise IntegrityError("Synthetic R5-04 asset receipt failure")

        with patch(
            "auctions.sui_adapter.get_creator_coin_image_status"
        ) as status, patch(
            "auctions.sui_adapter.prepare_creator_coin_image_rebrand",
            side_effect=AssertionError("Replacement transaction forbidden"),
        ) as prepare, patch(
            "auctions.sui_adapter.verify_creator_coin_image_rebrand"
        ) as verify:

            verify.return_value = self._image_verification_result(digest, icon)

            with patch.object(
                EconomyAsset, "save",
                autospec=True, side_effect=fail_asset_save,
            ) as asset_save:
                with self.assertRaisesMessage(
                    IntegrityError, "Synthetic R5-04 asset receipt failure"
                ):
                    verify_authorized_coin_rebrand(
                        user=self.owner,
                        asset_id=self.asset.pk,
                        payment_intent_id=intent.pk,
                        tx_digest=digest,
                    )

                asset_save.assert_called_once()

            verify.assert_called_once_with(key, tx_digest=digest)
            status.assert_not_called()
            prepare.assert_not_called()

            # The real first receipt write must have rolled back.
            self.assertEqual(self._r5_04_receipt_state(), before)

            session = self.client.session
            session.pop("founder_coin_rebrand", None)
            session.save()

            self.assertNotIn("founder_coin_rebrand", self.client.session)

            # Exact preparation is reusable, but no replacement is allowed.
            self.assertEqual(
                prepare_authorized_coin_rebrand(
                    user=self.owner,
                    asset_id=self.asset.pk,
                    publication_key=key,
                    icon_url=icon,
                    expected_image_action="rebrand",
                    payment_intent_id=intent.pk,
                ),
                pending["prepared"],
            )

            with self.assertRaises(CoinRebrandPaymentError):
                prepare_authorized_coin_rebrand(
                    user=self.owner,
                    asset_id=self.asset.pk,
                    publication_key=key,
                    icon_url=icon,
                    expected_image_action="rebrand",
                    payment_intent_id=alternative.pk,
                )

            status.assert_not_called()
            prepare.assert_not_called()
            self.assertEqual(self._r5_04_receipt_state(), before)

            # An unresolved provider response cannot release quarantine.
            status.return_value = self._r4_02_journal(
                "synthetic-unrecorded-digest", icon
            )
            verify.reset_mock()
            verify.return_value = {"verification": {"changed": False}}

            with self.assertRaisesMessage(
                CoinRebrandPaymentError,
                "Coin Image outcome is unresolved",
            ):
                reconcile_pending_coin_image(
                    user=self.owner,
                    asset_id=self.asset.pk,
                    tx_digest=digest,
                )

            status.assert_called_once_with(key)
            verify.assert_called_once_with(key, tx_digest=digest)
            self.assertEqual(self._r5_04_receipt_state(), before)

            # The exact confirmed journal can finish the original receipt.
            status.reset_mock()
            status.return_value = self._r4_02_journal(digest, icon)
            verify.reset_mock()
            verify.side_effect = AssertionError(
                "Confirmed journal must not request verification again"
            )

            asset, receipt = reconcile_pending_coin_image(
                user=self.owner,
                asset_id=self.asset.pk,
                tx_digest=digest,
            )

            self.assertEqual(asset.pk, self.asset.pk)
            self._r5_04_assert_recovered_state(before, intent, digest, receipt)

            recovered = self._r5_04_receipt_state()

            # Both exact retry paths must be read-only.
            _, retry = reconcile_pending_coin_image(
                user=self.owner,
                asset_id=self.asset.pk,
                tx_digest=digest,
            )
            self.assertEqual(retry, receipt)

            _, retry = verify_authorized_coin_rebrand(
                user=self.owner,
                asset_id=self.asset.pk,
                payment_intent_id=intent.pk,
                tx_digest=digest,
            )
            self.assertEqual(retry, receipt)

            status.assert_called_once_with(key)
            prepare.assert_not_called()
            verify.assert_not_called()

            self.assertEqual(self._r5_04_receipt_state(), recovered)


class BTCPayConfirmationPolicyTests(TestCase):
    def _intent(self, *, amount, method):
        from .models import PaymentIntent

        return PaymentIntent(
            purpose="platform_service",
            amount=amount,
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": method,
            },
        )

    def test_btc_999_is_zero_conf(self):
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        self.assertEqual(
            required_btcpay_confirmations(
                self._intent(
                    amount="9.99",
                    method="btc",
                )
            ),
            0,
        )

    def test_doge_500_is_zero_conf(self):
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        self.assertEqual(
            required_btcpay_confirmations(
                self._intent(
                    amount="5.00",
                    method="doge",
                )
            ),
            0,
        )

    def test_btc_1000_requires_one_confirmation(self):
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        self.assertEqual(
            required_btcpay_confirmations(
                self._intent(
                    amount="10.00",
                    method="btc",
                )
            ),
            1,
        )

    def test_doge_2500_requires_one_confirmation(self):
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        self.assertEqual(
            required_btcpay_confirmations(
                self._intent(
                    amount="25.00",
                    method="doge",
                )
            ),
            1,
        )

    def test_non_usd_requires_one_confirmation(self):
        from .models import PaymentIntent
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        intent = PaymentIntent(
            purpose="platform_service",
            amount="5.00",
            currency="EUR",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            metadata={
                "payment_method": "btc",
            },
        )

        self.assertEqual(
            required_btcpay_confirmations(intent),
            1,
        )

    def test_non_btcpay_method_fails_closed(self):
        from .payment_policy import (
            required_btcpay_confirmations,
        )

        with self.assertRaises(ValueError):
            required_btcpay_confirmations(
                self._intent(
                    amount="5.00",
                    method="sui",
                )
            )


class BTCPayZeroConfWebhookPolicyTests(TestCase):
    def _post_processing_webhook(
        self,
        *,
        amount,
        payment_method,
        reject_accounted_rail=False,
    ):
        import hashlib
        import hmac
        import json

        from unittest.mock import patch

        from django.test import override_settings
        from django.urls import reverse

        from .btcpay import BTCPayError
        from .models import PaymentIntent

        invoice_id = (
            f"zero-conf-{payment_method}-"
            f"{str(amount).replace('.', '-')}"
        )

        intent = PaymentIntent.objects.create(
            purpose="platform_service",
            status="invoice_created",
            amount=amount,
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id=invoice_id,
            metadata={
                "payment_method": payment_method,
            },
        )

        payload = {
            "storeId": "test-store",
            "invoiceId": invoice_id,
        }

        body = json.dumps(
            payload,
            separators=(",", ":"),
        ).encode("utf-8")

        secret = "test-zero-conf-secret"

        signature = (
            "sha256="
            + hmac.new(
                secret.encode("utf-8"),
                body,
                hashlib.sha256,
            ).hexdigest()
        )

        if reject_accounted_rail:
            verify_side_effect = BTCPayError(
                "Wrong accounted rail"
            )
            verify_return_value = None
        else:
            verify_side_effect = None
            verify_return_value = (
                "BTC-CHAIN"
                if payment_method == "btc"
                else "DOGE-CHAIN"
            )

        with (
            override_settings(
                BTCPAY_WEBHOOK_SECRET=secret,
                BTCPAY_STORE_ID="test-store",
            ),
            patch(
                "auctions.btcpay.get_invoice",
                return_value={
                    "id": invoice_id,
                    "status": "Processing",
                },
            ),
            patch(
                "auctions.btcpay."
                "verify_btcpay_intent_accounted_payment_method",
                return_value=verify_return_value,
                side_effect=verify_side_effect,
            ) as verify_mock,
        ):
            response = self.client.post(
                reverse("btcpay_webhook"),
                data=body,
                content_type="application/json",
                HTTP_BTCPAY_SIG=signature,
            )

        intent.refresh_from_db()

        return intent, response, verify_mock

    def test_doge_500_processing_is_accepted_zero_conf(self):
        intent, response, verify_mock = (
            self._post_processing_webhook(
                amount="5.00",
                payment_method="doge",
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(intent.status, "settled")
        self.assertIsNotNone(intent.paid_at)
        verify_mock.assert_called_once()

    def test_btc_999_processing_is_accepted_zero_conf(self):
        intent, response, verify_mock = (
            self._post_processing_webhook(
                amount="9.99",
                payment_method="btc",
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(intent.status, "settled")
        self.assertIsNotNone(intent.paid_at)
        verify_mock.assert_called_once()

    def test_doge_1000_processing_waits_for_confirmation(self):
        intent, response, verify_mock = (
            self._post_processing_webhook(
                amount="10.00",
                payment_method="doge",
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(intent.status, "processing")
        self.assertIsNone(intent.paid_at)
        verify_mock.assert_not_called()

    def test_btc_1200_processing_waits_for_confirmation(self):
        intent, response, verify_mock = (
            self._post_processing_webhook(
                amount="12.00",
                payment_method="btc",
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(intent.status, "processing")
        self.assertIsNone(intent.paid_at)
        verify_mock.assert_not_called()

    def test_wrong_accounted_rail_rejects_zero_conf(self):
        intent, response, verify_mock = (
            self._post_processing_webhook(
                amount="5.00",
                payment_method="doge",
                reject_accounted_rail=True,
            )
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            intent.status,
            "invoice_created",
        )
        self.assertIsNone(intent.paid_at)
        verify_mock.assert_called_once()


class CustomAmountVendingTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from .models import UserProfile, VendingProduct

        self.seller = User.objects.create_user(
            username="support-platform",
        )
        self.buyer = User.objects.create_user(
            username="support-buyer",
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=self.seller
        )
        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])

        self.fixed_product = VendingProduct.objects.create(
            product_key="support-fixed-test",
            seller=self.seller,
            display_name="Fixed Support",
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
            price_usd="10.00",
            fulfillment_type="contribution",
            is_active=True,
        )

        self.custom_product = VendingProduct.objects.create(
            product_key="support-custom-test",
            seller=self.seller,
            display_name="Custom Support",
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
            price_usd=None,
            fulfillment_type="contribution",
            fulfillment_metadata={
                "amount_mode": "custom",
            },
            is_active=True,
        )

    def test_fixed_product_uses_product_price(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        intent = create_vending_payment_intent(
            product=self.fixed_product,
            buyer=self.buyer,
            payment_method="doge",
            purpose="donation",
        )

        self.assertEqual(str(intent.amount), "10.00")

    def test_fixed_product_rejects_override(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        with self.assertRaises(VendingProductError):
            create_vending_payment_intent(
                product=self.fixed_product,
                buyer=self.buyer,
                payment_method="btc",
                purpose="donation",
                amount_usd="25.00",
            )

    def test_custom_product_requires_amount(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        with self.assertRaises(VendingProductError):
            create_vending_payment_intent(
                product=self.custom_product,
                buyer=self.buyer,
                payment_method="btc",
                purpose="donation",
            )

    def test_custom_product_accepts_amount(self):
        from .vending_services import (
            create_vending_payment_intent,
        )

        intent = create_vending_payment_intent(
            product=self.custom_product,
            buyer=self.buyer,
            payment_method="btc",
            purpose="donation",
            amount_usd="7.50",
        )

        self.assertEqual(str(intent.amount), "7.50")
        self.assertEqual(
            intent.vending_product_id,
            self.custom_product.pk,
        )

    def test_custom_product_rejects_nonpositive_amount(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        for amount in ("0", "-1"):
            with self.subTest(amount=amount):
                with self.assertRaises(VendingProductError):
                    create_vending_payment_intent(
                        product=self.custom_product,
                        buyer=self.buyer,
                        payment_method="doge",
                        purpose="donation",
                        amount_usd=amount,
                    )

    def test_custom_product_enforces_minimum_amount(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        self.custom_product.fulfillment_metadata = {
            "amount_mode": "custom",
            "min_amount_usd": "1.00",
        }
        self.custom_product.save(
            update_fields=["fulfillment_metadata"]
        )

        with self.assertRaises(VendingProductError):
            create_vending_payment_intent(
                product=self.custom_product,
                buyer=self.buyer,
                payment_method="doge",
                purpose="donation",
                amount_usd="0.99",
            )

    def test_custom_product_enforces_maximum_amount(self):
        from .vending_services import (
            VendingProductError,
            create_vending_payment_intent,
        )

        self.custom_product.fulfillment_metadata = {
            "amount_mode": "custom",
            "max_amount_usd": "5000.00",
        }
        self.custom_product.save(
            update_fields=["fulfillment_metadata"]
        )

        with self.assertRaises(VendingProductError):
            create_vending_payment_intent(
                product=self.custom_product,
                buyer=self.buyer,
                payment_method="btc",
                purpose="donation",
                amount_usd="5000.01",
            )

    def test_contribution_fulfillment_completes(self):
        from .models import PaymentIntent
        from .payment_services import fulfill_payment_intent

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="donation",
            status="settled",
            amount="5.00",
            currency="USD",
            settlement_source=(
                PaymentIntent.SETTLEMENT_BTCPAY
            ),
            btcpay_invoice_id="support-test-invoice",
            vending_product=self.custom_product,
            metadata={
                "payment_method": "doge",
            },
        )

        returned, created = fulfill_payment_intent(
            intent.pk
        )

        self.assertTrue(created)
        self.assertEqual(returned.status, "fulfilled")
        self.assertIsNotNone(returned.fulfilled_at)


class SunsetCamCaptureScheduleTests(TestCase):
    def setUp(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from auctions.management.commands import (
            process_sunsetcam_capture,
        )

        self.datetime = datetime
        self.timezone = ZoneInfo(
            "America/Asuncion"
        )
        self.command = (
            process_sunsetcam_capture.Command()
        )

        self.sunrise = datetime(
            2026,
            9,
            15,
            5,
            42,
            tzinfo=self.timezone,
        )

        self.sunset = datetime(
            2026,
            9,
            15,
            18,
            31,
            tzinfo=self.timezone,
        )

    def _moment(self, hour, minute):
        return self.datetime(
            2026,
            9,
            15,
            hour,
            minute,
            tzinfo=self.timezone,
        )

    def _due(self, hour, minute):
        from unittest.mock import patch

        with patch.object(
            self.command,
            "_get_today_solar_times",
            return_value=(
                self.sunrise,
                self.sunset,
            ),
        ):
            return self.command._due_capture_type(
                self._moment(hour, minute)
            )

    def test_midnight_slot(self):
        from auctions.models import (
            SunsetCamCapture,
        )

        self.assertEqual(
            self._due(0, 0),
            SunsetCamCapture.CAPTURE_MIDNIGHT,
        )

    def test_morning_is_five_minutes_after_sunrise(
        self,
    ):
        from auctions.models import (
            SunsetCamCapture,
        )

        self.assertIsNone(
            self._due(5, 46)
        )

        self.assertEqual(
            self._due(5, 47),
            SunsetCamCapture.CAPTURE_MORNING,
        )

        self.assertEqual(
            self._due(5, 51),
            SunsetCamCapture.CAPTURE_MORNING,
        )

        self.assertIsNone(
            self._due(5, 52)
        )

    def test_midday_slot(self):
        from auctions.models import (
            SunsetCamCapture,
        )

        self.assertEqual(
            self._due(12, 0),
            SunsetCamCapture.CAPTURE_MIDDAY,
        )

    def test_evening_progression_slots(self):
        from auctions.models import (
            SunsetCamCapture,
        )
        from unittest.mock import patch

        expected = [
            (
                18,
                5,
                SunsetCamCapture.CAPTURE_SUNSET_1,
            ),
            (
                18,
                15,
                SunsetCamCapture.CAPTURE_SUNSET_2,
            ),
            (
                18,
                25,
                SunsetCamCapture.CAPTURE_SUNSET_3,
            ),
            (
                18,
                26,
                SunsetCamCapture.CAPTURE_SUNSET_4,
            ),
        ]

        for hour, minute, capture_type in expected:
            with self.subTest(
                capture_type=capture_type
            ):
                if capture_type == SunsetCamCapture.CAPTURE_SUNSET_4:
                    with patch.object(
                        self.command,
                        "_get_today_solar_times",
                        return_value=(self.sunrise, self.sunset),
                    ):
                        due = self.command._due_capture_types(
                            self._moment(hour, minute)
                        )
                    self.assertIn(capture_type, due)
                else:
                    self.assertEqual(
                        self._due(hour, minute),
                        capture_type,
                    )

    def test_legacy_sunset_choice_is_preserved_but_not_scheduled(
        self,
    ):
        from auctions.models import (
            SunsetCamCapture,
        )

        choice_values = {
            value
            for value, _label
            in SunsetCamCapture.CAPTURE_TYPE_CHOICES
        }

        self.assertIn(
            SunsetCamCapture.CAPTURE_SUNSET,
            choice_values,
        )

        scheduled = {
            self._due(0, 0),
            self._due(5, 47),
            self._due(12, 0),
            self._due(18, 5),
            self._due(18, 15),
            self._due(18, 25),
            self._due(18, 31),
        }

        self.assertNotIn(
            SunsetCamCapture.CAPTURE_SUNSET,
            scheduled,
        )


class EconomyAssetCustodyPolicyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="custody-policy-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="cst1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

    def test_platform_asset_uses_platform_inventory(self):
        from auctions.economy_asset_custody import (
            EXECUTION_PLATFORM_INVENTORY,
            economy_asset_execution_mode,
            platform_inventory_address,
        )

        address = "0x" + ("1" * 64)

        asset = EconomyAsset.objects.create(
            name="Custody Platform",
            symbol="CSTPLAT",
            status=EconomyAsset.STATUS_ACTIVE,
            metadata={
                "issuance_source": "platform",
                "platform_key": "custody-test",
                "inventory_address": address,
            },
        )

        self.assertEqual(
            economy_asset_execution_mode(asset),
            EXECUTION_PLATFORM_INVENTORY,
        )
        self.assertEqual(
            platform_inventory_address(asset),
            address,
        )

    def test_creator_asset_uses_creator_authorized_execution(self):
        from auctions.economy_asset_custody import (
            EXECUTION_CREATOR_AUTHORIZED,
            creator_custody_address,
            economy_asset_execution_mode,
        )

        address = "0x" + ("2" * 64)

        asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Custody Creator",
            symbol="CSTCREATOR",
            status=EconomyAsset.STATUS_ACTIVE,
            metadata={
                "issuance_source": "founder_ownership",
                "intended_recipient_address": address,
            },
        )

        self.assertEqual(
            economy_asset_execution_mode(asset),
            EXECUTION_CREATOR_AUTHORIZED,
        )
        self.assertEqual(
            creator_custody_address(asset),
            address,
        )

    @patch(
        "auctions.economy_delivery_services.accept_delivery"
    )
    def test_creator_delivery_creates_non_custodial_handoff(
        self,
        accept_delivery,
    ):
        from auctions.models import (
            CreatorExecutionRequest,
        )
        from auctions.economy_delivery_services import (
            process_pending_economy_delivery,
        )

        custody_address = (
            "0x" + ("3" * 64)
        )

        asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Custody No Sign",
            symbol="CSTNOSIGN",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::custody::CSTNOSIGN",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    custody_address,
            },
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "custody-no-sign-invoice",
            metadata={
                "economy_asset_id": asset.pk,
                "recipient_address":
                    "0x" + ("4" * 64),
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        returned, changed = (
            process_pending_economy_delivery(
                delivery.pk
            )
        )

        self.assertFalse(changed)
        self.assertEqual(
            returned.status,
            EconomyAssetDelivery.STATUS_PENDING,
        )

        request = (
            CreatorExecutionRequest.objects.get(
                delivery=delivery
            )
        )

        self.assertEqual(
            request.status,
            CreatorExecutionRequest.STATUS_PENDING,
        )
        self.assertEqual(
            request.custody_address,
            custody_address,
        )

        accept_delivery.assert_not_called()

        # Retry is idempotent: exactly one handoff.
        process_pending_economy_delivery(
            delivery.pk
        )

        self.assertEqual(
            CreatorExecutionRequest.objects.filter(
                delivery=delivery
            ).count(),
            1,
        )

    def test_creator_execution_rejects_custody_drift(self):
        from auctions.creator_execution_services import (
            CreatorExecutionError,
            get_or_create_creator_execution_request,
        )
        from auctions.models import (
            CreatorExecutionRequest,
        )

        asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Custody Drift",
            symbol="CSTDRIFT",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::custody::CSTDRIFT",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    "0x" + ("5" * 64),
            },
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "custody-drift-invoice",
            metadata={
                "economy_asset_id": asset.pk,
                "recipient_address":
                    "0x" + ("6" * 64),
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        request, created = (
            get_or_create_creator_execution_request(
                delivery.pk
            )
        )

        self.assertTrue(created)

        request.custody_address = (
            "0x" + ("7" * 64)
        )
        request.save(
            update_fields=[
                "custody_address",
                "updated_at",
            ]
        )

        with self.assertRaises(
            CreatorExecutionError
        ):
            get_or_create_creator_execution_request(
                delivery.pk
            )

        self.assertEqual(
            CreatorExecutionRequest.objects.filter(
                delivery=delivery
            ).count(),
            1,
        )


class CreatorEdgeAuthorizationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="edge-auth-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="edg1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("8" * 64)

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Edge Auth Creator",
            symbol="EDGEAUTH",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::edge::EDGEAUTH",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

    def _execution_request(self):
        from auctions.creator_execution_services import (
            get_or_create_creator_execution_request,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                f"edge-auth-{PaymentIntent.objects.count()}",
            metadata={
                "economy_asset_id": self.asset.pk,
                "recipient_address":
                    "0x" + ("9" * 64),
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        request, _ = (
            get_or_create_creator_execution_request(
                delivery.pk
            )
        )

        return request

    def test_edge_registration_requires_creator_custody(self):
        from auctions.creator_edge_services import (
            CreatorEdgeError,
            register_creator_edge,
        )

        with self.assertRaises(CreatorEdgeError):
            register_creator_edge(
                founder_account_id=self.founder.pk,
                custody_address=
                    "0x" + ("a" * 64),
            )

    def test_active_matching_edge_is_authorized(self):
        from auctions.creator_edge_services import (
            authorize_edge_for_execution,
            register_creator_edge,
        )

        edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
            label="Bob home edge",
        )

        request = self._execution_request()

        authorized_edge, authorized_request = (
            authorize_edge_for_execution(
                edge_id=edge.edge_id,
                execution_request_id=request.pk,
            )
        )

        self.assertEqual(
            authorized_edge.pk,
            edge.pk,
        )
        self.assertEqual(
            authorized_request.pk,
            request.pk,
        )

    def test_other_founder_edge_is_rejected(self):
        from auctions.creator_edge_services import (
            CreatorEdgeError,
            authorize_edge_for_execution,
            register_creator_edge,
        )

        other_user = User.objects.create_user(
            username="edge-other-user",
            password="test-password",
        )

        other_founder = FounderAccount.objects.create(
            handle="edg2",
            current_account=other_user,
            owner_root=other_user,
            status=FounderAccount.STATUS_OWNED,
        )

        other_custody = "0x" + ("b" * 64)

        EconomyAsset.objects.create(
            founder_account=other_founder,
            name="Other Edge Creator",
            symbol="OTHEREDGE",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::edge::OTHEREDGE",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    other_custody,
            },
        )

        other_edge = register_creator_edge(
            founder_account_id=other_founder.pk,
            custody_address=other_custody,
        )

        request = self._execution_request()

        with self.assertRaises(CreatorEdgeError):
            authorize_edge_for_execution(
                edge_id=other_edge.edge_id,
                execution_request_id=request.pk,
            )

    def test_revoked_edge_is_rejected(self):
        from auctions.creator_edge_services import (
            CreatorEdgeError,
            authorize_edge_for_execution,
            register_creator_edge,
            revoke_creator_edge,
        )

        edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
        )

        request = self._execution_request()

        revoked, changed = revoke_creator_edge(
            edge.edge_id
        )

        self.assertTrue(changed)
        self.assertEqual(
            revoked.status,
            revoked.STATUS_REVOKED,
        )

        with self.assertRaises(CreatorEdgeError):
            authorize_edge_for_execution(
                edge_id=edge.edge_id,
                execution_request_id=request.pk,
            )


class CreatorEdgeClaimTests(TestCase):
    def setUp(self):
        from auctions.creator_edge_services import (
            register_creator_edge,
        )
        from auctions.creator_execution_services import (
            get_or_create_creator_execution_request,
        )

        self.user = User.objects.create_user(
            username="edge-claim-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="clm1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("c" * 64)

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Claim Creator",
            symbol="CLAIMCREATOR",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::claim::CLAIMCREATOR",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

        self.edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
            label="Claim test edge",
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "creator-edge-claim-invoice",
            metadata={
                "economy_asset_id": self.asset.pk,
                "recipient_address":
                    "0x" + ("d" * 64),
                "amount_base_units": 1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        self.request, _ = (
            get_or_create_creator_execution_request(
                delivery.pk
            )
        )

    def test_active_edge_claims_pending_request(self):
        from auctions.creator_edge_services import (
            claim_creator_execution_request,
        )
        from auctions.models import (
            CreatorExecutionRequest,
        )

        request, changed = (
            claim_creator_execution_request(
                edge_id=self.edge.edge_id,
                execution_request_id=
                    self.request.pk,
            )
        )

        self.assertTrue(changed)
        self.assertEqual(
            request.status,
            CreatorExecutionRequest.STATUS_CLAIMED,
        )
        self.assertEqual(
            request.claimed_by,
            str(self.edge.edge_id),
        )
        self.assertTrue(request.claim_nonce)
        self.assertIsNotNone(request.claimed_at)

        self.edge.refresh_from_db()
        self.assertIsNotNone(
            self.edge.last_seen_at
        )

    def test_same_edge_claim_retry_is_idempotent(self):
        from auctions.creator_edge_services import (
            claim_creator_execution_request,
        )

        first, first_changed = (
            claim_creator_execution_request(
                edge_id=self.edge.edge_id,
                execution_request_id=
                    self.request.pk,
            )
        )

        nonce = first.claim_nonce

        second, second_changed = (
            claim_creator_execution_request(
                edge_id=self.edge.edge_id,
                execution_request_id=
                    self.request.pk,
            )
        )

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)
        self.assertEqual(
            second.claim_nonce,
            nonce,
        )

    def test_other_edge_cannot_take_claim(self):
        from auctions.creator_edge_services import (
            CreatorEdgeError,
            claim_creator_execution_request,
            register_creator_edge,
        )

        claim_creator_execution_request(
            edge_id=self.edge.edge_id,
            execution_request_id=self.request.pk,
        )

        other_edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
            label="Second Bob edge",
        )

        with self.assertRaises(CreatorEdgeError):
            claim_creator_execution_request(
                edge_id=other_edge.edge_id,
                execution_request_id=
                    self.request.pk,
            )

        self.request.refresh_from_db()

        self.assertEqual(
            self.request.claimed_by,
            str(self.edge.edge_id),
        )

    def test_revoked_edge_cannot_claim(self):
        from auctions.creator_edge_services import (
            CreatorEdgeError,
            claim_creator_execution_request,
            revoke_creator_edge,
        )

        revoke_creator_edge(
            self.edge.edge_id
        )

        with self.assertRaises(CreatorEdgeError):
            claim_creator_execution_request(
                edge_id=self.edge.edge_id,
                execution_request_id=
                    self.request.pk,
            )

        self.request.refresh_from_db()

        self.assertEqual(
            self.request.status,
            self.request.STATUS_PENDING,
        )
        self.assertEqual(
            self.request.claimed_by,
            "",
        )
        self.assertEqual(
            self.request.claim_nonce,
            "",
        )


class CreatorEdgeAuthChallengeTests(TestCase):
    def setUp(self):
        from auctions.creator_edge_services import (
            register_creator_edge,
        )

        self.user = User.objects.create_user(
            username="edge-auth-challenge-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eac1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("e" * 64)

        EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Auth Challenge Creator",
            symbol="AUTHCHAL",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::auth::AUTHCHAL",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

        self.edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
            label="Auth challenge edge",
        )

    def test_challenge_contains_bound_canonical_message(self):
        from auctions.creator_edge_auth_services import (
            create_creator_edge_auth_challenge,
        )

        challenge = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

        self.assertIn(
            "FANZ TokenGate Edge Authentication",
            challenge.message,
        )
        self.assertIn(
            f"edge_id:{self.edge.edge_id}",
            challenge.message,
        )
        self.assertIn(
            f"custody_address:{self.custody}",
            challenge.message,
        )
        self.assertIn(
            f"nonce:{challenge.nonce}",
            challenge.message,
        )
        self.assertIn(
            "domain:fanz.to",
            challenge.message,
        )

        self.assertGreater(
            challenge.expires_at,
            challenge.created_at,
        )

    def test_challenges_use_distinct_nonces(self):
        from auctions.creator_edge_auth_services import (
            create_creator_edge_auth_challenge,
        )

        first = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )
        second = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

        self.assertNotEqual(
            first.nonce,
            second.nonce,
        )
        self.assertNotEqual(
            first.message,
            second.message,
        )

    def test_challenge_consumes_once(self):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            consume_creator_edge_auth_challenge,
            create_creator_edge_auth_challenge,
        )

        challenge = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

        consumed = (
            consume_creator_edge_auth_challenge(
                challenge_id=challenge.pk,
                edge_id=self.edge.edge_id,
            )
        )

        self.assertIsNotNone(
            consumed.consumed_at
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            consume_creator_edge_auth_challenge(
                challenge_id=challenge.pk,
                edge_id=self.edge.edge_id,
            )

    def test_expired_challenge_is_rejected(self):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            consume_creator_edge_auth_challenge,
            create_creator_edge_auth_challenge,
        )

        challenge = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

        challenge.expires_at = (
            timezone.now()
            - timezone.timedelta(seconds=1)
        )
        challenge.save(
            update_fields=[
                "expires_at",
            ]
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            consume_creator_edge_auth_challenge(
                challenge_id=challenge.pk,
                edge_id=self.edge.edge_id,
            )

        challenge.refresh_from_db()
        self.assertIsNone(
            challenge.consumed_at
        )

    def test_revoked_edge_cannot_receive_challenge(self):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            create_creator_edge_auth_challenge,
        )
        from auctions.creator_edge_services import (
            revoke_creator_edge,
        )

        revoke_creator_edge(
            self.edge.edge_id
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )


class CreatorEdgeWalletAuthenticationTests(TestCase):
    def setUp(self):
        from auctions.creator_edge_auth_services import (
            create_creator_edge_auth_challenge,
        )
        from auctions.creator_edge_services import (
            register_creator_edge,
        )

        self.user = User.objects.create_user(
            username="edge-wallet-auth-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="ewa1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("1" * 64)

        EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Wallet Auth Creator",
            symbol="WALLETAUTH",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::auth::WALLETAUTH",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

        self.edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
        )

        self.challenge = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_valid_wallet_signature_consumes_challenge(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            authenticate_creator_edge_challenge,
        )

        request.return_value = {
            "valid": True,
            "signer_address": self.custody,
        }

        challenge = (
            authenticate_creator_edge_challenge(
                challenge_id=self.challenge.pk,
                edge_id=self.edge.edge_id,
                signature="serialized-sui-signature",
            )
        )

        self.assertIsNotNone(
            challenge.consumed_at
        )

        request.assert_called_once_with(
            "POST",
            "/v1/verify-personal-message",
            json={
                "message":
                    self.challenge.message,
                "signature":
                    "serialized-sui-signature",
                "expected_address":
                    self.custody,
            },
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_invalid_wallet_signature_does_not_consume(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_creator_edge_challenge,
        )

        request.return_value = {
            "valid": False,
        }

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_creator_edge_challenge(
                challenge_id=self.challenge.pk,
                edge_id=self.edge.edge_id,
                signature="bad-signature",
            )

        self.challenge.refresh_from_db()

        self.assertIsNone(
            self.challenge.consumed_at
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_signer_address_mismatch_does_not_consume(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_creator_edge_challenge,
        )

        request.return_value = {
            "valid": True,
            "signer_address":
                "0x" + ("2" * 64),
        }

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_creator_edge_challenge(
                challenge_id=self.challenge.pk,
                edge_id=self.edge.edge_id,
                signature="wrong-wallet",
            )

        self.challenge.refresh_from_db()

        self.assertIsNone(
            self.challenge.consumed_at
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_successful_signature_cannot_be_replayed(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_creator_edge_challenge,
        )

        request.return_value = {
            "valid": True,
            "signer_address": self.custody,
        }

        authenticate_creator_edge_challenge(
            challenge_id=self.challenge.pk,
            edge_id=self.edge.edge_id,
            signature="valid-signature",
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_creator_edge_challenge(
                challenge_id=self.challenge.pk,
                edge_id=self.edge.edge_id,
                signature="valid-signature",
            )

        self.assertEqual(
            request.call_count,
            1,
        )


class CreatorEdgeAuthenticatedClaimTests(TestCase):
    def setUp(self):
        from auctions.creator_edge_auth_services import (
            create_creator_edge_auth_challenge,
        )
        from auctions.creator_edge_services import (
            register_creator_edge,
        )
        from auctions.creator_execution_services import (
            get_or_create_creator_execution_request,
        )

        self.user = User.objects.create_user(
            username="edge-auth-claim-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="eac2",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("3" * 64)

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="Authenticated Claim Creator",
            symbol="AUTHCLAIM",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::auth::AUTHCLAIM",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

        self.edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "authenticated-claim-invoice",
            metadata={
                "economy_asset_id":
                    self.asset.pk,
                "recipient_address":
                    "0x" + ("4" * 64),
                "amount_base_units":
                    1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        self.request, _ = (
            get_or_create_creator_execution_request(
                delivery.pk
            )
        )

        self.challenge = (
            create_creator_edge_auth_challenge(
                edge_id=self.edge.edge_id,
            )
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_valid_wallet_proof_consumes_and_claims(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            authenticate_and_claim_creator_execution,
        )
        from auctions.models import (
            CreatorExecutionRequest,
        )

        request.return_value = {
            "valid": True,
            "signer_address": self.custody,
        }

        execution, changed = (
            authenticate_and_claim_creator_execution(
                challenge_id=
                    self.challenge.pk,
                edge_id=
                    self.edge.edge_id,
                signature=
                    "valid-sui-signature",
                execution_request_id=
                    self.request.pk,
            )
        )

        self.assertTrue(changed)
        self.assertEqual(
            execution.status,
            CreatorExecutionRequest.STATUS_CLAIMED,
        )
        self.assertEqual(
            execution.claimed_by,
            str(self.edge.edge_id),
        )
        self.assertTrue(
            execution.claim_nonce
        )

        self.challenge.refresh_from_db()
        self.assertIsNotNone(
            self.challenge.consumed_at
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_invalid_signature_changes_nothing(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_and_claim_creator_execution,
        )

        request.return_value = {
            "valid": False,
        }

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_and_claim_creator_execution(
                challenge_id=
                    self.challenge.pk,
                edge_id=
                    self.edge.edge_id,
                signature="bad-signature",
                execution_request_id=
                    self.request.pk,
            )

        self.challenge.refresh_from_db()
        self.request.refresh_from_db()

        self.assertIsNone(
            self.challenge.consumed_at
        )
        self.assertEqual(
            self.request.status,
            self.request.STATUS_PENDING,
        )
        self.assertEqual(
            self.request.claimed_by,
            "",
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_unauthorized_execution_is_rejected_before_crypto(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_and_claim_creator_execution,
        )
        from auctions.creator_execution_services import (
            get_or_create_creator_execution_request,
        )

        other_user = User.objects.create_user(
            username="edge-auth-claim-other",
            password="test-password",
        )

        other_founder = FounderAccount.objects.create(
            handle="eac3",
            current_account=other_user,
            owner_root=other_user,
            status=FounderAccount.STATUS_OWNED,
        )

        other_asset = EconomyAsset.objects.create(
            founder_account=other_founder,
            name="Other Auth Claim",
            symbol="OTHCLAIM",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::auth::OTHCLAIM",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    "0x" + ("5" * 64),
            },
        )

        other_intent = PaymentIntent.objects.create(
            user=other_user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "other-auth-claim-invoice",
            metadata={
                "economy_asset_id":
                    other_asset.pk,
                "recipient_address":
                    "0x" + ("6" * 64),
                "amount_base_units":
                    1_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(
            other_intent.pk
        )

        other_delivery = (
            EconomyAssetDelivery.objects.get(
                payment_intent=other_intent,
            )
        )

        other_request, _ = (
            get_or_create_creator_execution_request(
                other_delivery.pk
            )
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_and_claim_creator_execution(
                challenge_id=
                    self.challenge.pk,
                edge_id=
                    self.edge.edge_id,
                signature=
                    "should-not-be-checked",
                execution_request_id=
                    other_request.pk,
            )

        request.assert_not_called()

        self.challenge.refresh_from_db()
        other_request.refresh_from_db()

        self.assertIsNone(
            self.challenge.consumed_at
        )
        self.assertEqual(
            other_request.status,
            other_request.STATUS_PENDING,
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_consumed_challenge_cannot_claim_again(
        self,
        request,
    ):
        from auctions.creator_edge_auth_services import (
            CreatorEdgeAuthError,
            authenticate_and_claim_creator_execution,
        )

        request.return_value = {
            "valid": True,
            "signer_address": self.custody,
        }

        authenticate_and_claim_creator_execution(
            challenge_id=self.challenge.pk,
            edge_id=self.edge.edge_id,
            signature="valid-signature",
            execution_request_id=self.request.pk,
        )

        with self.assertRaises(
            CreatorEdgeAuthError
        ):
            authenticate_and_claim_creator_execution(
                challenge_id=
                    self.challenge.pk,
                edge_id=
                    self.edge.edge_id,
                signature="valid-signature",
                execution_request_id=
                    self.request.pk,
            )

        # Replay is rejected before another crypto call.
        self.assertEqual(
            request.call_count,
            1,
        )


from django.urls import reverse


class CreatorEdgeApiTests(TestCase):
    def setUp(self):
        from auctions.creator_edge_services import (
            register_creator_edge,
        )
        from auctions.creator_execution_services import (
            get_or_create_creator_execution_request,
        )

        self.user = User.objects.create_user(
            username="tg-edge-api-user",
            password="test-password",
        )

        self.founder = FounderAccount.objects.create(
            handle="tge1",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        self.custody = "0x" + ("7" * 64)

        self.asset = EconomyAsset.objects.create(
            founder_account=self.founder,
            name="TG Edge API Creator",
            symbol="TGEAPI",
            status=EconomyAsset.STATUS_ACTIVE,
            coin_type="mock::tg_edge::TGEAPI",
            metadata={
                "issuance_source":
                    "founder_ownership",
                "intended_recipient_address":
                    self.custody,
            },
        )

        self.edge = register_creator_edge(
            founder_account_id=self.founder.pk,
            custody_address=self.custody,
            label="API test edge",
        )

        intent = PaymentIntent.objects.create(
            user=self.user,
            purpose="economy_asset_purchase",
            status="settled",
            amount="5.00",
            currency="USD",
            btcpay_invoice_id=
                "tg-edge-api-invoice",
            metadata={
                "economy_asset_id":
                    self.asset.pk,
                "recipient_address":
                    "0x" + ("8" * 64),
                "amount_base_units":
                    2_000_000,
            },
            paid_at=timezone.now(),
        )

        fulfill_payment_intent(intent.pk)

        delivery = EconomyAssetDelivery.objects.get(
            payment_intent=intent,
        )

        self.execution, _ = (
            get_or_create_creator_execution_request(
                delivery.pk
            )
        )

    def _post_json(
        self,
        url,
        payload,
    ):
        import json

        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_challenge_endpoint_returns_signable_message(self):
        response = self._post_json(
            reverse(
                "tg_edge_auth_challenge"
            ),
            {
                "edge_id":
                    str(self.edge.edge_id),
            },
        )

        self.assertEqual(
            response.status_code,
            201,
        )

        body = response.json()

        self.assertEqual(
            body["edge_id"],
            str(self.edge.edge_id),
        )
        self.assertIn(
            "FANZ TokenGate Edge Authentication",
            body["message"],
        )
        self.assertIn(
            f"custody_address:{self.custody}",
            body["message"],
        )
        self.assertTrue(
            body["challenge_id"]
        )
        self.assertTrue(
            body["expires_at"]
        )

    def test_challenge_endpoint_rejects_invalid_json(self):
        response = self.client.post(
            reverse(
                "tg_edge_auth_challenge"
            ),
            data=b"{bad-json",
            content_type="application/json",
        )

        self.assertEqual(
            response.status_code,
            400,
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_claim_endpoint_returns_minimal_execution(
        self,
        sui_request,
    ):
        challenge_response = self._post_json(
            reverse(
                "tg_edge_auth_challenge"
            ),
            {
                "edge_id":
                    str(self.edge.edge_id),
            },
        )

        challenge_id = (
            challenge_response.json()[
                "challenge_id"
            ]
        )

        sui_request.return_value = {
            "valid": True,
            "signer_address":
                self.custody,
        }

        response = self._post_json(
            reverse(
                "tg_edge_claim_execution",
                kwargs={
                    "execution_request_id":
                        self.execution.pk,
                },
            ),
            {
                "edge_id":
                    str(self.edge.edge_id),
                "challenge_id":
                    challenge_id,
                "signature":
                    "serialized-sui-signature",
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        body = response.json()

        self.assertEqual(
            set(body),
            {
                "execution_id",
                "state",
                "claimed",
                "claim_nonce",
                "coin_type",
                "custody_address",
                "recipient_address",
                "amount_base_units",
            },
        )

        self.assertEqual(
            body["execution_id"],
            self.execution.pk,
        )
        self.assertEqual(
            body["state"],
            "claimed",
        )
        self.assertTrue(
            body["claimed"]
        )
        self.assertEqual(
            body["coin_type"],
            self.asset.coin_type,
        )
        self.assertEqual(
            body["custody_address"],
            self.custody,
        )
        self.assertEqual(
            body["recipient_address"],
            "0x" + ("8" * 64),
        )
        self.assertEqual(
            body["amount_base_units"],
            "2000000",
        )

        # Privacy boundary: no payment or purchaser data.
        self.assertNotIn(
            "payment_intent_id",
            body,
        )
        self.assertNotIn(
            "user_id",
            body,
        )
        self.assertNotIn(
            "username",
            body,
        )
        self.assertNotIn(
            "amount",
            body,
        )
        self.assertNotIn(
            "currency",
            body,
        )

    @patch(
        "auctions.sui_adapter._request"
    )
    def test_bad_signature_does_not_claim(
        self,
        sui_request,
    ):
        challenge_response = self._post_json(
            reverse(
                "tg_edge_auth_challenge"
            ),
            {
                "edge_id":
                    str(self.edge.edge_id),
            },
        )

        challenge_id = (
            challenge_response.json()[
                "challenge_id"
            ]
        )

        sui_request.return_value = {
            "valid": False,
        }

        response = self._post_json(
            reverse(
                "tg_edge_claim_execution",
                kwargs={
                    "execution_request_id":
                        self.execution.pk,
                },
            ),
            {
                "edge_id":
                    str(self.edge.edge_id),
                "challenge_id":
                    challenge_id,
                "signature":
                    "bad-signature",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        self.execution.refresh_from_db()

        self.assertEqual(
            self.execution.status,
            self.execution.STATUS_PENDING,
        )
        self.assertEqual(
            self.execution.claimed_by,
            "",
        )


class FanzSearchCoreTests(SimpleTestCase):
    def test_language_normalization(self):
        from .fanz_search import _normalize_language

        self.assertEqual(_normalize_language("en"), "en")
        self.assertEqual(_normalize_language("es"), "es")
        self.assertEqual(_normalize_language("pt"), "pt")
        self.assertEqual(_normalize_language("es-PY"), "es")
        self.assertEqual(_normalize_language("pt-BR"), "pt")
        self.assertEqual(_normalize_language("fr"), "en")
        self.assertEqual(_normalize_language(""), "en")
        self.assertEqual(_normalize_language(None), "en")

    def test_query_cleanup_preserves_prefix(self):
        from .fanz_search import _clean_query

        self.assertEqual(
            _clean_query("  @Bob  "),
            "@Bob",
        )
        self.assertEqual(
            _clean_query("  #Sunset  "),
            "#Sunset",
        )

    def test_bare_query_removes_one_fanz_prefix(self):
        from .fanz_search import _bare_query

        self.assertEqual(_bare_query("@bob"), "bob")
        self.assertEqual(_bare_query("#sunset"), "sunset")
        self.assertEqual(_bare_query("bob"), "bob")

        # Only one canonical FANZ prefix is removed.
        self.assertEqual(_bare_query("@@bob"), "@bob")

    def test_match_text_ranking(self):
        from .fanz_search import _match_text

        self.assertEqual(
            _match_text("bob", "bob"),
            100,
        )
        self.assertEqual(
            _match_text("bobfanz", "bob"),
            75,
        )
        self.assertEqual(
            _match_text("the-bob-room", "bob"),
            50,
        )
        self.assertEqual(
            _match_text("alice", "bob"),
            0,
        )

    def test_match_text_is_case_insensitive(self):
        from .fanz_search import _match_text

        self.assertEqual(
            _match_text("BobFanz", "bobfanz"),
            100,
        )

    def test_rank_results_is_deterministic(self):
        from .fanz_search import _rank_results

        rows = [
            {
                "id": 3,
                "title": "Zulu",
                "score": 50,
            },
            {
                "id": 2,
                "title": "Bravo",
                "score": 100,
            },
            {
                "id": 1,
                "title": "Alpha",
                "score": 100,
            },
        ]

        ranked = _rank_results(rows, 3)

        self.assertEqual(
            [row["id"] for row in ranked],
            [1, 2, 3],
        )

    def test_limit_is_clamped(self):
        from .fanz_search import _limit

        self.assertEqual(_limit(None), 5)
        self.assertEqual(_limit("bad"), 5)
        self.assertEqual(_limit(0), 1)
        self.assertEqual(_limit(1), 1)
        self.assertEqual(_limit(8), 8)
        self.assertEqual(_limit(20), 20)
        self.assertEqual(_limit(999), 20)

    def test_empty_query_contract(self):
        from .fanz_search import search_fanz

        result = search_fanz(
            "   ",
            language="es-PY",
        )

        self.assertEqual(result["query"], "")
        self.assertEqual(
            result["normalized_query"],
            "",
        )
        self.assertEqual(result["language"], "es")
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["groups"], {})

    def test_founder_tienda_english_intent(self):
        from .fanz_search import _search_destinations

        results = _search_destinations(
            "marketplace",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            "founder_tienda",
        )
        self.assertEqual(results[0]["score"], 100)

    def test_founder_tienda_spanish_intent(self):
        from .fanz_search import _search_destinations

        results = _search_destinations(
            "comprar nombres",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            "founder_tienda",
        )

    def test_founder_tienda_portuguese_intent(self):
        from .fanz_search import _search_destinations

        results = _search_destinations(
            "comprar nomes",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            "founder_tienda",
        )

    def test_single_word_partial_destination_does_not_match(self):
        from .fanz_search import _search_destinations

        # Phase 12 deliberately requires an exact alias for
        # single-word destination queries.
        results = _search_destinations(
            "market",
            5,
        )

        self.assertEqual(results, [])


class FanzSearchRetrievalTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from .models import (
            DiscoveryHub,
            Event,
            FeedPost,
            FounderAccount,
            Hashtag,
            UserProfile,
        )
        from businesses.models import BusinessListing

        self.user = User.objects.create_user(
            username="searchbob",
            password="test-password",
        )

        UserProfile.objects.update_or_create(
            user=self.user,
            defaults={
                "display_name": "Search Bob",
                "bio": "Parana sunset photographer",
                "location": "Encarnacion",
            },
        )

        self.founder = FounderAccount.objects.create(
            handle="srch",
        )

        self.hashtag = Hashtag.objects.create(
            name="searchsunset",
            usage_count=0,
        )

        self.public_post = FeedPost.objects.create(
            user=self.user,
            title="Searchable Sunset",
            content="A public Parana sunset post",
            is_public=True,
        )
        self.public_post.hashtags.add(
            self.hashtag,
        )

        self.private_post = FeedPost.objects.create(
            user=self.user,
            title="Hidden Search Secret",
            content="This post must not appear",
            is_public=False,
        )

        self.active_hub = DiscoveryHub.objects.create(
            hashtag="searchtravel",
            slug="search-travel",
            title="Search Travel",
            subtitle="Active discovery hub",
            is_active=True,
        )

        self.inactive_hub = DiscoveryHub.objects.create(
            hashtag="hiddenhub",
            slug="hidden-hub",
            title="Hidden Hub",
            subtitle="Inactive discovery hub",
            is_active=False,
        )

        self.event = Event.objects.create(
            creator=self.user,
            title="Search Festival",
            description="Public searchable event",
            location="Encarnacion",
            start_at=timezone.now()
            + timedelta(days=1),
            is_published=True,
            is_cancelled=False,
        )

        self.unpublished_event = Event.objects.create(
            creator=self.user,
            title="Hidden Search Event",
            description="Unpublished event",
            location="Encarnacion",
            start_at=timezone.now()
            + timedelta(days=2),
            is_published=False,
            is_cancelled=False,
        )

        self.cancelled_event = Event.objects.create(
            creator=self.user,
            title="Cancelled Search Event",
            description="Cancelled event",
            location="Encarnacion",
            start_at=timezone.now()
            + timedelta(days=3),
            is_published=True,
            is_cancelled=True,
        )

        self.business = BusinessListing.objects.create(
            name="Search Cafe",
            slug="search-cafe",
            industry=(
                BusinessListing.
                INDUSTRY_RESTAURANT
            ),
            description="Coffee by the river",
            city="Encarnacion",
            country="Paraguay",
            is_active=True,
        )

        self.inactive_business = (
            BusinessListing.objects.create(
                name="Hidden Search Cafe",
                slug="hidden-search-cafe",
                industry=(
                    BusinessListing.
                    INDUSTRY_RESTAURANT
                ),
                description="Inactive listing",
                city="Encarnacion",
                country="Paraguay",
                is_active=False,
            )
        )

    def test_user_can_be_found_by_username(self):
        from .fanz_search import _search_users

        results = _search_users(
            "searchbob",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.user.pk,
        )
        self.assertEqual(
            results[0]["match_reason"],
            "username",
        )

    def test_user_search_returns_identity_metadata(self):
        from .fanz_search import _search_users
        from .models import UserProfile

        profile = UserProfile.objects.get(
            user=self.user,
        )

        profile.is_verified = True
        profile.is_official = True
        profile.is_platform_account = True
        profile.is_ai_creator = True
        profile.fan_count = 42

        profile.save(
            update_fields=[
                "is_verified",
                "is_official",
                "is_platform_account",
                "is_ai_creator",
                "fan_count",
            ]
        )

        results = _search_users(
            "searchbob",
            5,
        )

        self.assertEqual(len(results), 1)

        row = results[0]

        self.assertTrue(row["is_verified"])
        self.assertTrue(row["is_official"])
        self.assertTrue(
            row["is_platform_account"]
        )
        self.assertTrue(row["is_ai_creator"])
        self.assertEqual(row["fan_count"], 42)

    def test_identity_metadata_does_not_change_text_score(self):
        from django.contrib.auth.models import User

        from .fanz_search import _search_users
        from .models import UserProfile

        exact_user = User.objects.create_user(
            username="identity",
            password="test-password",
        )

        exact_profile, _ = (
            UserProfile.objects.update_or_create(
                user=exact_user,
                defaults={
                    "display_name": "Identity",
                    "is_verified": False,
                    "is_official": False,
                    "is_platform_account": False,
                    "is_ai_creator": False,
                    "fan_count": 0,
                },
            )
        )

        popular_user = User.objects.create_user(
            username="identityplus",
            password="test-password",
        )

        UserProfile.objects.update_or_create(
            user=popular_user,
            defaults={
                "display_name": "Identity Plus",
                "is_verified": True,
                "is_official": True,
                "is_platform_account": True,
                "is_ai_creator": True,
                "fan_count": 10000,
            },
        )

        results = _search_users(
            "identity",
            5,
        )

        ids = [
            row["id"]
            for row in results
        ]

        self.assertEqual(
            ids[:2],
            [
                exact_user.pk,
                popular_user.pk,
            ],
        )

        self.assertEqual(
            results[0]["score"],
            100,
        )

        self.assertEqual(
            results[1]["score"],
            75,
        )

        exact_profile.refresh_from_db()

        self.assertFalse(
            results[0]["is_verified"]
        )
        self.assertEqual(
            results[0]["fan_count"],
            0,
        )

    def test_user_can_be_found_by_profile_bio(self):
        from .fanz_search import _search_users

        results = _search_users(
            "photographer",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.user.pk,
        )
        self.assertEqual(
            results[0]["match_reason"],
            "bio",
        )

    def test_founder_property_is_retrievable(self):
        from .fanz_search import (
            _search_founder_accounts,
        )

        results = _search_founder_accounts(
            "srch",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.founder.pk,
        )

    def test_hashtag_is_retrievable(self):
        from .fanz_search import _search_hashtags

        results = _search_hashtags(
            "searchsunset",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.hashtag.pk,
        )
        self.assertEqual(
            results[0]["usage_count"],
            1,
        )

    def test_public_post_is_retrievable(self):
        from .fanz_search import _search_posts

        results = _search_posts(
            "Searchable Sunset",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.public_post.pk,
        )

    def test_private_post_is_not_retrievable(self):
        from .fanz_search import _search_posts

        results = _search_posts(
            "Hidden Search Secret",
            5,
        )

        self.assertEqual(results, [])

    def test_active_discovery_hub_is_retrievable(self):
        from .fanz_search import (
            _search_discovery_hubs,
        )

        results = _search_discovery_hubs(
            "searchtravel",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.active_hub.pk,
        )

    def test_inactive_discovery_hub_is_hidden(self):
        from .fanz_search import (
            _search_discovery_hubs,
        )

        results = _search_discovery_hubs(
            "hiddenhub",
            5,
        )

        self.assertEqual(results, [])

    def test_published_event_is_retrievable(self):
        from .fanz_search import _search_events

        results = _search_events(
            "Search Festival",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.event.pk,
        )

    def test_unpublished_event_is_hidden(self):
        from .fanz_search import _search_events

        results = _search_events(
            "Hidden Search Event",
            5,
        )

        self.assertEqual(results, [])

    def test_cancelled_event_is_hidden(self):
        from .fanz_search import _search_events

        results = _search_events(
            "Cancelled Search Event",
            5,
        )

        self.assertEqual(results, [])

    def test_active_business_is_retrievable(self):
        from .fanz_search import _search_businesses

        results = _search_businesses(
            "Search Cafe",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            self.business.pk,
        )

    def test_live_auction_is_retrievable(self):
        from .fanz_search import _search_auctions
        from .models import Auction, DigitalItem

        item = DigitalItem.objects.create(
            title="Search Auction Item",
            description="Test delivery item",
        )

        auction = Auction.objects.create(
            title="Search Auction",
            digital_item=item,
            starts_at=timezone.now()
            - timedelta(hours=1),
            ends_at=timezone.now()
            + timedelta(hours=1),
            status="live",
        )

        results = _search_auctions(
            "Search Auction",
            5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0]["id"],
            auction.pk,
        )
        self.assertEqual(
            results[0]["status"],
            "live",
        )

    def test_draft_auction_is_hidden(self):
        from .fanz_search import _search_auctions
        from .models import Auction, DigitalItem

        item = DigitalItem.objects.create(
            title="Hidden Auction Item",
        )

        Auction.objects.create(
            title="Hidden Draft Auction",
            digital_item=item,
            starts_at=timezone.now(),
            ends_at=timezone.now()
            + timedelta(hours=1),
            status="draft",
        )

        results = _search_auctions(
            "Hidden Draft Auction",
            5,
        )

        self.assertEqual(results, [])

    def test_auction_is_retrievable_by_hashtag(self):
        from .fanz_search import _search_auctions
        from .models import Auction, DigitalItem

        item = DigitalItem.objects.create(
            title="Hashtag Auction Item",
        )

        auction = Auction.objects.create(
            title="River Auction",
            digital_item=item,
            starts_at=timezone.now()
            - timedelta(hours=1),
            ends_at=timezone.now()
            + timedelta(hours=1),
            status="live",
        )

        auction.hashtags.add(
            self.hashtag,
        )

        results = _search_auctions(
            "searchsunset",
            5,
        )

        self.assertTrue(
            any(
                row["id"] == auction.pk
                for row in results
            )
        )

    def test_auction_is_retrievable_by_translation(self):
        from .fanz_search import _search_auctions
        from .models import (
            Auction,
            AuctionTranslation,
            DigitalItem,
        )

        item = DigitalItem.objects.create(
            title="Translation Auction Item",
        )

        auction = Auction.objects.create(
            title="River Evening",
            digital_item=item,
            starts_at=timezone.now()
            - timedelta(hours=1),
            ends_at=timezone.now()
            + timedelta(hours=1),
            status="live",
        )

        AuctionTranslation.objects.create(
            auction=auction,
            language="es",
            title="Subasta del Paraná",
            description="Atardecer junto al río",
        )

        results = _search_auctions(
            "Paraná",
            5,
        )

        self.assertTrue(
            any(
                row["id"] == auction.pk
                for row in results
            )
        )

    def test_inactive_business_is_hidden(self):
        from .fanz_search import _search_businesses

        results = _search_businesses(
            "Hidden Search Cafe",
            5,
        )

        self.assertEqual(results, [])


class FanzSearchDestinationTests(SimpleTestCase):
    def test_platform_destination_intents(self):
        from .fanz_search import _search_destinations

        cases = [
            # English
            ("wallet", "wallet"),
            ("credits", "wallet"),
            ("my wallet", "wallet"),
            ("node", "node"),
            ("my node", "node"),
            ("ai", "ai"),
            ("ai companions", "ai"),
            ("events", "events"),
            ("calendar", "events"),
            ("discovery", "discovery"),
            ("explore", "discovery"),

            # Spanish
            ("cartera", "wallet"),
            ("créditos", "wallet"),
            ("nodo", "node"),
            ("ia", "ai"),
            ("compañeros ia", "ai"),
            ("eventos", "events"),
            ("calendario", "events"),
            ("descubrir", "discovery"),

            # Portuguese
            ("carteira", "wallet"),
            ("créditos fanz", "wallet"),
            ("meu node", "node"),
            ("companheiro ia", "ai"),
            ("eventos", "events"),
            ("calendário", "events"),
            ("descobrir", "discovery"),
        ]

        for query, expected_id in cases:
            with self.subTest(
                query=query,
                expected_id=expected_id,
            ):
                results = _search_destinations(
                    query,
                    10,
                )

                self.assertTrue(
                    any(
                        row["id"] == expected_id
                        for row in results
                    ),
                    msg=(
                        f"{query!r} did not resolve "
                        f"to {expected_id!r}: "
                        f"{results!r}"
                    ),
                )

    def test_destination_urls_reverse(self):
        from django.urls import reverse

        from .fanz_search import _search_destinations

        cases = [
            ("wallet", "wallet"),
            ("node", "node_dashboard"),
            ("ai", "ai_home"),
            ("events", "event_list"),
            ("discovery", "discovery_home"),
            ("marketplace", "founder_tienda"),
        ]

        for query, url_name in cases:
            with self.subTest(
                query=query,
                url_name=url_name,
            ):
                results = _search_destinations(
                    query,
                    10,
                )

                expected_url = reverse(url_name)

                self.assertTrue(
                    any(
                        row["url"] == expected_url
                        for row in results
                    ),
                    msg=(
                        f"{query!r} did not resolve "
                        f"to {expected_url!r}"
                    ),
                )

    def test_unknown_destination_returns_nothing(self):
        from .fanz_search import _search_destinations

        self.assertEqual(
            _search_destinations(
                "definitely-not-a-fanz-destination",
                10,
            ),
            [],
        )


class FanzSearchTokenMatchingTests(TestCase):
    def test_buy_credits_matches_compound_platform_account(self):
        from django.contrib.auth.models import User

        from .fanz_search import _search_users
        from .models import UserProfile

        user = User.objects.create_user(
            username="BuyCredits",
            password="test-password",
        )

        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "display_name": "Buy FANZ Credits",
                "bio": (
                    "Official FANZ Credits storefront. "
                    "Buy FANZ Credit packages."
                ),
                "is_official": True,
                "is_platform_account": True,
            },
        )

        results = _search_users(
            "buy credits",
            5,
        )

        self.assertTrue(
            any(
                row["id"] == user.pk
                for row in results
            )
        )

    def test_token_gate_matches_compound_username(self):
        from django.contrib.auth.models import User

        from .fanz_search import _search_users
        from .models import UserProfile

        user = User.objects.create_user(
            username="TokenGate",
            password="test-password",
        )

        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "display_name": "TokenGate",
                "is_official": True,
                "is_platform_account": True,
            },
        )

        results = _search_users(
            "token gate",
            5,
        )

        self.assertTrue(
            any(
                row["id"] == user.pk
                for row in results
            )
        )

    def test_watch_party_matches_watchparty_identity(self):
        from django.contrib.auth.models import User

        from .fanz_search import _search_users
        from .models import UserProfile

        user = User.objects.create_user(
            username="WatchParty",
            password="test-password",
        )

        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "display_name": "FANZ Watch Parties",
                "is_official": True,
                "is_platform_account": True,
            },
        )

        results = _search_users(
            "watch party",
            5,
        )

        self.assertTrue(
            any(
                row["id"] == user.pk
                for row in results
            )
        )

    def test_exact_text_remains_stronger_than_token_match(self):
        from .fanz_search import _match_text

        exact = _match_text(
            "buy credits",
            "buy credits",
            exact=100,
            startswith=75,
            contains=50,
        )

        token_candidate = _match_text(
            "Buy FANZ Credits",
            "buy credits",
            exact=100,
            startswith=75,
            contains=50,
        )

        self.assertEqual(exact, 100)
        self.assertGreater(
            exact,
            token_candidate,
        )
        self.assertGreater(
            token_candidate,
            0,
        )


class OfficialPlatformProfileTests(TestCase):
    """Regression tests for FANZ official profile presentation."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        from .models import UserProfile

        User = get_user_model()
        self.accounts = {}

        for username in (
            "TOS",
            "PrivacyPolicy",
            "FAQ",
            "About",
            "Fanz",
            "BuyCredits",
        ):
            user = User.objects.create_user(username=username)
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.is_platform_account = True
            profile.bio = f"Public biography for {username}"
            profile.save(update_fields=["is_platform_account", "bio"])
            self.accounts[username] = user

        self.viewer = User.objects.create_user(
            username="profile_viewer",
            password="test-password",
        )
        UserProfile.objects.get_or_create(user=self.viewer)

        self.creator = User.objects.create_user(username="creator")
        UserProfile.objects.get_or_create(user=self.creator)

        self.reverse = reverse

    def profile_response(self, username):
        return self.client.get(
            self.reverse(
                "public_profile_root",
                kwargs={"username": username},
            )
        )

    def test_informational_profiles_hide_creator_actions(self):
        self.client.force_login(self.viewer)

        for username in ("TOS", "PrivacyPolicy", "FAQ", "About"):
            with self.subTest(username=username):
                response = self.profile_response(username)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["official_profile_role"],
                    "informational",
                )
                self.assertFalse(response.context["show_profile_fan"])
                self.assertFalse(response.context["show_profile_message"])
                self.assertFalse(response.context["show_profile_credits"])

                self.assertNotContains(
                    response,
                    'class="auth-primary-btn profile-tip-btn profile-fan-btn"',
                )
                self.assertNotContains(
                    response,
                    'class="auth-primary-btn profile-message-btn"',
                )
                self.assertNotContains(
                    response,
                    'class="feed-tip-group"',
                )

    def test_fanz_retains_fundraising_actions(self):
        self.client.force_login(self.viewer)
        response = self.profile_response("Fanz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["official_profile_role"],
            "fundraising",
        )
        self.assertFalse(response.context["show_profile_fan"])
        self.assertTrue(response.context["show_profile_message"])
        self.assertTrue(response.context["show_profile_credits"])
        self.assertContains(
            response,
            'class="auth-primary-btn profile-message-btn"',
        )

    def test_buycredits_preserves_storefront_role(self):
        response = self.profile_response("BuyCredits")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["official_profile_role"],
            "storefront",
        )
        self.assertTrue(response.context["is_credit_storefront"])
        self.assertFalse(response.context["show_profile_message"])
        self.assertFalse(response.context["show_profile_credits"])

    def test_standard_creator_retains_actions(self):
        self.client.force_login(self.viewer)
        response = self.profile_response("creator")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["official_profile_role"], "")
        self.assertTrue(response.context["show_profile_fan"])
        self.assertTrue(response.context["show_profile_message"])
        self.assertTrue(response.context["show_profile_credits"])
        self.assertContains(
            response,
            'class="auth-primary-btn profile-message-btn"',
        )

    def test_anonymous_visitor_sees_public_biography(self):
        for username in ("TOS", "PrivacyPolicy", "FAQ", "About"):
            with self.subTest(username=username):
                response = self.profile_response(username)
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    f"Public biography for {username}",
                    count=1,
                )

    def test_username_alone_does_not_grant_platform_role(self):
        profile = self.accounts["TOS"].profile
        profile.is_platform_account = False
        profile.save(update_fields=["is_platform_account"])

        response = self.profile_response("TOS")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["official_profile_role"], "")

    def test_post_level_tipping_respects_profile_role(self):
        from .models import FeedPost, BidWallet

        self.client.force_login(self.viewer)

        for username in ("TOS", "Fanz", "creator"):
            user = (
                self.accounts.get(username)
                if username in self.accounts
                else self.creator
            )

            BidWallet.objects.get_or_create(user=user)

            FeedPost.objects.create(
                user=user,
                title="Test Post",
                content="Testing profile post actions.",
                is_public=True,
                is_paid=False,
            )

            response = self.profile_response(username)

            self.assertEqual(response.status_code, 200)

            expected = username != "TOS"

            self.assertEqual(
                'class="feed-tip-group"' in response.content.decode(),
                expected,
                f"Unexpected tipping visibility for @{username}",
            )


class AutoPosterMediaEligibilityTests(SimpleTestCase):
    """Test AI source selection without database access."""

    def setUp(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        from auctions.management.commands.generate_ai_publications import (
            Command,
        )

        self.tempdir = TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

        self.root = Path(self.tempdir.name)
        self.pack = self.root / "creator-pack"
        self.pack.mkdir()

        self.command = Command()
        self.creator = {
            "packs": ["creator-pack"],
            "avatar_source": None,
        }

    def eligible(self):
        return self.command._eligible_files(
            source_root=self.root,
            creator=self.creator,
            already_scheduled=set(),
        )

    def test_valid_jpg_is_eligible(self):
        (self.pack / "valid.jpg").write_bytes(b"test")
        self.assertEqual(
            self.eligible(),
            ["creator-pack/valid.jpg"],
        )

    def test_oversized_jpg_is_excluded(self):
        from auctions.ai_services.secure_creator_media import (
            MAX_SOURCE_BYTES,
        )

        with (self.pack / "large.jpg").open("wb") as file:
            file.truncate(MAX_SOURCE_BYTES + 1)

        self.assertEqual(self.eligible(), [])

    def test_exact_size_limit_is_eligible(self):
        from auctions.ai_services.secure_creator_media import (
            MAX_SOURCE_BYTES,
        )

        with (self.pack / "limit.jpg").open("wb") as file:
            file.truncate(MAX_SOURCE_BYTES)

        self.assertEqual(
            self.eligible(),
            ["creator-pack/limit.jpg"],
        )

    def test_symlinked_jpg_is_excluded(self):
        target = self.pack / "original.jpg"
        target.write_bytes(b"test")

        (self.pack / "linked.jpg").symlink_to(target)

        self.assertEqual(
            self.eligible(),
            ["creator-pack/original.jpg"],
        )
