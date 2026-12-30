from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .btc_forever_contract import (
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
    order_binding,
)
from .btc_forever_services import prepare_customer_checkout
from .btc_forever_checkout_transport import (
    prepare_provider_checkout,
)
from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    BTCForeverPaymentClaim,
    PaymentIntent,
    UserProfile,
    VendingProduct,
)


PAYER = "0x" + "a" * 64
RECIPIENT = "0x" + "b" * 64
DIGEST = "A" * 43

MODULE = "auctions.btc_forever_sui_verification"


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=True,
    BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED=True,
    BTC_FOREVER_SUI_WALLET_ENABLED=True,
    BTC_FOREVER_SUI_VERIFICATION_ENABLED=True,
    BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED=True,
    BTC_FOREVER_SUI_RECIPIENT_ADDRESS=RECIPIENT,
)
class BTCForeverSuiCheckoutUITests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.buyer = User.objects.create_user(
            username="suiwalletbuyer"
        )

        seller = User.objects.create_user(
            username="suiwalletplatform"
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=seller
        )

        profile.is_platform_account = True
        profile.save()

        VendingProduct.objects.create(
            seller=seller,
            product_key=PRODUCT_KEY,
            display_name="Synthetic BTC Forever",
            price_usd=PRICE_USD,
            fulfillment_type=SERVICE_KEY,
            mode=VendingProduct.MODE_PAY,
            settlement_mode=VendingProduct.SETTLEMENT_PLATFORM,
        )

        key = uuid4()
        message = "The world forgets. Bitcoin remembers."

        prepare_customer_checkout(
            buyer=self.buyer,
            request_id=key,
            message=message,
            consent=True,
            expected_binding=order_binding(
                key, self.buyer.pk, message
            ),
            method="sui",
        )

        self.order = BTCForeverOrder.objects.get(pk=key)

        now = timezone.now()

        with patch(
            "auctions.sui_quote_services.quote_sui_payment",
            return_value={
                "quote": {
                    "network": "mainnet",
                    "recipient_address": RECIPIENT,
                    "amount_mist": "1000000000",
                    "amount_sui": "1",
                    "sui_usd_price": "7",
                    "quoted_at": now.isoformat(),
                    "quote_expires_at": (
                        now + timedelta(minutes=15)
                    ).isoformat(),
                }
            },
        ):
            prepare_provider_checkout(
                buyer=self.buyer,
                order_id=self.order.pk,
            )

        self.client.force_login(self.buyer)

        self.begin_url = reverse(
            "btc_forever_sui_begin",
            kwargs={"order_id": self.order.pk},
        )

        self.proof_url = reverse(
            "btc_forever_sui_proof",
            kwargs={"order_id": self.order.pk},
        )

        self.verify_url = reverse(
            "btc_forever_sui_verify",
            kwargs={"order_id": self.order.pk},
        )

        signature_patch = patch(
            MODULE + ".verify_personal_message"
        )

        payment_patch = patch(
            MODULE + ".verify_sui_payment"
        )

        self.signature = signature_patch.start()
        self.payment = payment_patch.start()

        self.addCleanup(signature_patch.stop)
        self.addCleanup(payment_patch.stop)

        self.signature.return_value = {
            "valid": True,
            "signer_address": PAYER,
        }

        self.payment.side_effect = lambda **kwargs: {
            "verification": {
                "network": "mainnet",
                "tx_digest": DIGEST,
                "sender_address": PAYER,
                "recipient_address": RECIPIENT,
                "coin_type": "0x2::sui::SUI",
                "success": True,
                "sufficient": True,
                "received_mist": "1000000000",
                "minimum_amount_mist": "1000000000",
                "checkpoint_timestamp_ms": str(
                    int(timezone.now().timestamp() * 1000)
                    + 1000
                ),
            }
        }

    def begin(self, payer=PAYER):
        return self.client.post(
            self.begin_url,
            {"payer_address": payer},
        )

    def proof(self):
        return self.client.post(
            self.proof_url,
            {
                "payer_address": PAYER,
                "tx_digest": DIGEST,
            },
        )

    def verify(self, **overrides):
        data = {
            "payer_address": PAYER,
            "tx_digest": DIGEST,
            "signature": "synthetic-wallet-signature",
        }

        data.update(overrides)

        return self.client.post(self.verify_url, data)

    def assert_unpaid(self):
        self.order.refresh_from_db()

        self.assertEqual(
            self.order.status, "awaiting_payment"
        )

        self.assertIsNone(self.order.paid_at)

        self.assertEqual(
            BTCForeverPaymentClaim.objects.count(), 0
        )

    def tearDown(self):
        self.assertEqual(
            BTCForeverPublication.objects.count(), 0
        )

    def test_wallet_begin_returns_frozen_amount(self):
        response = self.begin()

        self.assertEqual(response.status_code, 200)

        result = response.json()

        self.assertTrue(result["can_submit_wallet_payment"])
        self.assertEqual(result["amount_mist"], "1000000000")
        self.assertEqual(result["recipient_address"], RECIPIENT)

        self.assert_unpaid()

    def test_repeated_begin_is_recovery_only(self):
        self.assertEqual(self.begin().status_code, 200)

        response = self.begin()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["recovery_only"])

        self.assertFalse(
            response.json()["can_submit_wallet_payment"]
        )

        self.assertNotIn(
            "recipient_address", response.json()
        )

        self.assertNotIn(
            "amount_mist", response.json()
        )

    def test_foreign_wallet_order_rejected(self):
        other = get_user_model().objects.create_user(
            username="foreignwalletbuyer"
        )

        self.client.force_login(other)

        self.assertEqual(self.begin().status_code, 400)
        self.assertEqual(self.proof().status_code, 400)
        self.assertEqual(self.verify().status_code, 400)

        self.payment.assert_not_called()

    def test_wallet_gate_fails_closed(self):
        with override_settings(
            BTC_FOREVER_SUI_WALLET_ENABLED=False
        ):
            self.assertEqual(self.begin().status_code, 404)
            self.assertEqual(self.proof().status_code, 404)
            self.assertEqual(self.verify().status_code, 404)

        self.payment.assert_not_called()

    def test_recipient_cannot_be_payer(self):
        response = self.begin(RECIPIENT)

        self.assertEqual(response.status_code, 400)
        self.assert_unpaid()

    def test_proof_requires_frozen_attempt(self):
        self.assertEqual(self.proof().status_code, 400)

        self.signature.assert_not_called()
        self.payment.assert_not_called()

    def test_exact_wallet_proof_generated(self):
        self.assertEqual(self.begin().status_code, 200)

        response = self.proof()

        self.assertEqual(response.status_code, 200)

        message = response.json()["message"]

        self.assertTrue(
            message.startswith(
                "FANZ BTC Forever SUI payment proof v1\n"
            )
        )

        self.assertIn(DIGEST, message)
        self.assertIn(PAYER, message)

        self.signature.assert_not_called()
        self.payment.assert_not_called()

    def test_verified_settlement_authorizes_order(self):
        self.assertEqual(self.begin().status_code, 200)

        response = self.verify()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "paid")

        self.order.refresh_from_db()

        self.assertEqual(self.order.status, "paid")
        self.assertIsNotNone(self.order.paid_at)

        intent = PaymentIntent.objects.get(
            pk=self.order.payment_intent_id
        )

        self.assertEqual(intent.status, "settled")
        self.assertEqual(intent.settlement_reference, DIGEST)

        self.assertEqual(
            BTCForeverPaymentClaim.objects.count(), 1
        )

        self.signature.assert_called_once()
        self.payment.assert_called_once()

    def test_invalid_signature_cannot_settle(self):
        self.assertEqual(self.begin().status_code, 200)

        self.signature.return_value = {
            "valid": False,
            "signer_address": PAYER,
        }

        self.assertEqual(self.verify().status_code, 400)

        self.payment.assert_not_called()
        self.assert_unpaid()

    def test_duplicate_verification_is_idempotent(self):
        self.assertEqual(self.begin().status_code, 200)
        self.assertEqual(self.verify().status_code, 200)
        self.assertEqual(self.verify().status_code, 200)

        self.payment.assert_called_once()

        self.assertEqual(
            BTCForeverPaymentClaim.objects.count(), 1
        )

    def test_pending_payment_can_finish_after_checkout_disabled(self):
        self.assertEqual(self.begin().status_code, 200)

        with override_settings(
            BTC_FOREVER_CHECKOUT_ENABLED=False,
            BTC_FOREVER_PUBLICATION_ENABLED=False,
            BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=False,
            BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED=False,
        ):
            self.assertEqual(self.begin().status_code, 404)
            self.assertEqual(self.proof().status_code, 200)
            self.assertEqual(self.verify().status_code, 200)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")

    def test_wallet_endpoint_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)

        response = client.post(
            self.begin_url,
            {"payer_address": PAYER},
        )

        self.assertEqual(response.status_code, 403)

    def test_wrong_checkpoint_recipient_cannot_settle(self):
        self.assertEqual(self.begin().status_code, 200)

        proof = self.payment.side_effect()["verification"]
        proof["recipient_address"] = "0x" + "c" * 64

        self.payment.side_effect = None

        self.payment.return_value = {
            "verification": proof
        }

        response = self.verify()

        self.assertEqual(response.status_code, 400)
        self.assert_unpaid()

    def test_wallet_page_controls_enabled_for_fresh_quote(self):
        response = self.client.get(
            reverse(
                "btc_forever_order",
                kwargs={"order_id": self.order.pk},
            ) + "?lang=en"
        )

        self.assertEqual(response.status_code, 200)

        self.assertContains(response, 'id="btc-sui-wallet"')
        self.assertContains(response, 'data-recovery-only="false"')
        self.assertContains(response, 'id="btc-sui-wallet-pay"')
        self.assertNotContains(response, RECIPIENT)

    def test_wallet_recovery_page_survives_disabled_checkout(self):
        self.assertEqual(self.begin().status_code, 200)

        with override_settings(
            BTC_FOREVER_CHECKOUT_ENABLED=False,
            BTC_FOREVER_PUBLICATION_ENABLED=False,
            BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED=False,
            BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED=False,
        ):
            response = self.client.get(
                reverse(
                    "btc_forever_order",
                    kwargs={"order_id": self.order.pk},
                ) + "?lang=en"
            )

        self.assertEqual(response.status_code, 200)

        self.assertContains(response, 'data-recovery-only="true"')
        self.assertNotContains(response, 'id="btc-sui-wallet-pay"')
        self.assertNotContains(response, RECIPIENT)

    def test_disabled_wallet_gate_hides_payment_controls(self):
        with override_settings(
            BTC_FOREVER_SUI_WALLET_ENABLED=False
        ):
            response = self.client.get(
                reverse(
                    "btc_forever_order",
                    kwargs={"order_id": self.order.pk},
                ) + "?lang=en"
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="btc-sui-wallet"')

    def test_foreign_recovery_page_rejected(self):
        self.assertEqual(self.begin().status_code, 200)

        other = get_user_model().objects.create_user(
            username="foreignrecoveryviewer"
        )

        self.client.force_login(other)

        response = self.client.get(
            reverse(
                "btc_forever_order",
                kwargs={"order_id": self.order.pk},
            ) + "?lang=en"
        )

        self.assertEqual(response.status_code, 404)

    def test_paid_order_has_no_wallet_payment_controls(self):
        self.assertEqual(self.begin().status_code, 200)
        self.assertEqual(self.verify().status_code, 200)

        response = self.client.get(
            reverse(
                "btc_forever_order",
                kwargs={"order_id": self.order.pk},
            ) + "?lang=en"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="btc-sui-wallet"')
