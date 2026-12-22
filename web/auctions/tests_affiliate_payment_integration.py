from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from . import tests_autopost_public_payments as public_tests
from .ai_services.autopost_finalization import publish_ready_autopost
from .ai_services.autopost_publication_billing import (
    InsufficientPublicationCredits,
)
from .founder_services import (
    purchase_tienda_fixed_listing,
    transfer_founder_ownership,
)
from .models import (
    AffiliateCommission,
    AffiliateWeeklyPayout,
    AutoPostPublicationBillingReceipt,
    BidWallet,
    CreditPackage,
    CreditPurchase,
    FounderAccount,
    FounderListing,
    PaymentIntent,
    VendingProduct,
)
from .payment_services import fulfill_payment_intent
from .utils import get_system_wallet


def make_affiliate_wallet(customer):
    affiliate = get_user_model().objects.create_user(
        username=f"affiliate-test-{customer.pk}",
    )
    wallet, _ = BidWallet.objects.get_or_create(user=affiliate)
    wallet.credits = 0
    wallet.save(update_fields=["credits"])

    BidWallet.objects.filter(user=customer).update(
        referred_by=affiliate,
    )
    return affiliate


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=False,
)
class AffiliatePaymentIntegrationTests(TestCase):

    def setUp(self):
        self.customer = get_user_model().objects.create_user(
            username="affiliate-payment-customer",
        )
        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.customer,
        )
        self.wallet.credits = 2000
        self.wallet.save(update_fields=["credits"])

        self.affiliate = make_affiliate_wallet(self.customer)
        self.platform = get_system_wallet()

        self.package = CreditPackage.objects.create(
            name="Synthetic credit package",
            credits=101,
            price_usd=Decimal("10.00"),
        )

    def make_intent(self, *, vending=False, suffix="1"):
        product = None

        if vending:
            product = VendingProduct.objects.create(
                product_key=f"affiliate-test-{suffix}",
                seller=self.platform.user,
                display_name="Synthetic vending purchase",
                fulfillment_type="credit_package",
                price_usd=self.package.price_usd,
            )

        return PaymentIntent.objects.create(
            user=self.customer,
            purpose="credit_purchase",
            vending_product=product,
            credit_package=self.package,
            amount=self.package.price_usd,
            currency="USD",
            status="settled",
            settlement_source=PaymentIntent.SETTLEMENT_BTCPAY,
            btcpay_invoice_id=f"affiliate-test-invoice-{suffix}",
            paid_at=timezone.now(),
        )

    def verify_credit_commission(self, intent):
        fulfill_payment_intent(intent.pk)
        fulfill_payment_intent(intent.pk)

        purchase = CreditPurchase.objects.get(
            external_id=f"btcpay:{intent.btcpay_invoice_id}",
        )

        earning = AffiliateCommission.objects.get(
            source_kind="credit_purchase",
            source_id=purchase.pk,
        )

        self.assertEqual(earning.affiliate_id, self.affiliate.pk)
        self.assertEqual(earning.commission_credits, Decimal("10.10"))
        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertFalse(AffiliateWeeklyPayout.objects.exists())

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 2101)

    def test_classic_credit_purchase(self):
        self.verify_credit_commission(self.make_intent())

    def test_vending_credit_purchase(self):
        self.verify_credit_commission(
            self.make_intent(vending=True),
        )

    def test_fulfilled_purchase_not_backfilled(self):
        intent = self.make_intent()

        with override_settings(FANZ_AFFILIATE_ACCRUAL_ENABLED=False):
            fulfill_payment_intent(intent.pk)

        fulfill_payment_intent(intent.pk)

        self.assertFalse(AffiliateCommission.objects.exists())

    def test_original_founder_sale_and_p2p_exclusion(self):
        asset = FounderAccount.objects.create(
            handle="qzvx",
            owner_root=self.platform.user,
            status=FounderAccount.STATUS_LISTED,
        )

        listing = FounderListing.objects.create(
            founder_account=asset,
            seller_root=self.platform.user,
            listing_source=FounderListing.SOURCE_TIENDA,
            sale_type=FounderListing.SALE_FIXED,
            tienda_lane=FounderListing.TIENDA_FIXED,
            fixed_price_credits=500,
        )

        result = purchase_tienda_fixed_listing(
            listing=listing,
            buyer=self.customer,
        )

        earning = AffiliateCommission.objects.get(
            source_kind="founder_sale",
            source_id=result["ledger_record"].pk,
        )

        self.assertEqual(earning.affiliate_id, self.affiliate.pk)
        self.assertEqual(earning.commission_credits, Decimal("50.00"))

        buyer = get_user_model().objects.create_user(
            username="affiliate-resale-buyer",
        )

        wallet, _ = BidWallet.objects.get_or_create(user=buyer)
        wallet.referred_by = self.affiliate
        wallet.credits = 1000
        wallet.save()

        transfer_founder_ownership(
            founder_account=asset,
            buyer=buyer,
            sale_price_credits=500,
        )

        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertFalse(AffiliateWeeklyPayout.objects.exists())


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=False,
)
class AffiliateAutoPosterIntegrationTests(TestCase):

    make_publication = (
        public_tests.PublicAutoPostPaymentTests.make_publication
    )

    def setUp(self):
        public_tests.PublicAutoPostPaymentTests.setUp(self)
        self.affiliate = make_affiliate_wallet(self.user)

    def test_successful_publication_and_retry(self):
        publish_ready_autopost(self.publication.pk)
        publish_ready_autopost(self.publication.pk)

        receipt = AutoPostPublicationBillingReceipt.objects.get(
            public_publication=self.publication,
        )

        earning = AffiliateCommission.objects.get(
            source_kind="autopost_publication",
            source_id=receipt.pk,
        )

        self.assertEqual(earning.affiliate_id, self.affiliate.pk)
        self.assertEqual(earning.commission_credits, Decimal("1.00"))

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 15)

        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertFalse(AffiliateWeeklyPayout.objects.exists())

    def test_founder_publication_same_one_credit_commission(self):
        self.user.username = "qxyz"
        self.user.save(update_fields=["username"])

        FounderAccount.objects.create(
            handle="qxyz",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        publish_ready_autopost(self.publication.pk)

        earning = AffiliateCommission.objects.get(
            source_kind="autopost_publication",
        )

        self.assertEqual(earning.source_credits, 3)
        self.assertEqual(earning.commission_credits, Decimal("1.00"))

    def test_failed_publication_earns_nothing(self):
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        with self.assertRaises(InsufficientPublicationCredits):
            publish_ready_autopost(self.publication.pk)

        self.assertFalse(AffiliateCommission.objects.exists())
        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.exists()
        )
