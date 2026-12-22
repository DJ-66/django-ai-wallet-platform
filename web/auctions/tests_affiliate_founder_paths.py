from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from .affiliate_commissions import record_original_founder_sale
from .founder_cart_services import (
    create_founder_vending_reservation,
    purchase_founder_vending_reservation,
)
from .founder_services import (
    close_founder_blind_listing,
    place_founder_blind_bid,
)
from .models import (
    AffiliateCommission,
    AffiliatePayoutAllocation,
    AffiliateWeeklyPayout,
    BidWallet,
    FounderAccount,
    FounderCart,
    FounderCartItem,
    FounderListing,
    FounderOwnershipLedger,
    PaymentIntent,
    WalletTransaction,
)
from .payment_services import fulfill_payment_intent
from .utils import get_system_wallet


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=False,
)
class AffiliateOriginalFounderPathsTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.platform = get_system_wallet()

        self.affiliate = User.objects.create_user(
            username="founder-path-affiliate",
        )

        self.buyer = User.objects.create_user(
            username="founder-path-buyer",
            password="test-password",
        )

        self.affiliate_wallet, _ = BidWallet.objects.get_or_create(
            user=self.affiliate,
        )
        self.affiliate_wallet.credits = 0
        self.affiliate_wallet.save(update_fields=["credits"])

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.buyer,
        )

        self.wallet.credits = 100_000
        self.wallet.referred_by = self.affiliate

        self.wallet.save(
            update_fields=["credits", "referred_by"],
        )

    def assert_commission(self, ledger, price):
        earning = AffiliateCommission.objects.get(
            source_kind="founder_sale",
            source_id=ledger.pk,
        )

        self.assertEqual(ledger.sale_price_credits, price)
        self.assertEqual(earning.source_credits, price)

        self.assertEqual(
            earning.commission_credits,
            Decimal(price) / Decimal("10"),
        )

        self.assertEqual(
            earning.affiliate_id_snapshot,
            self.affiliate.pk,
        )

        self.assertEqual(
            earning.customer_id_snapshot,
            self.buyer.pk,
        )

        self.assertEqual(AffiliateCommission.objects.count(), 1)

        self.assert_no_payout()

        return earning

    def assert_no_payout(self):
        self.affiliate_wallet.refresh_from_db()

        self.assertEqual(self.affiliate_wallet.credits, 0)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assertEqual(AffiliatePayoutAllocation.objects.count(), 0)

    def make_blind_listing(self):
        self.wallet.credits = 2_000
        self.wallet.save(update_fields=["credits"])

        founder = FounderAccount.objects.create(
            handle="tblx",
            owner_root=self.platform.user,
            status=FounderAccount.STATUS_LISTED,
            floor_price_credits=200,
        )

        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform.user,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=timezone.now() - timedelta(days=1),
            ends_at=timezone.now() + timedelta(hours=1),
            status=FounderListing.STATUS_ACTIVE,
        )

        return founder, listing

    def expire(self, listing):
        listing.ends_at = timezone.now() - timedelta(seconds=1)
        listing.save(update_fields=["ends_at", "updated_at"])

    def test_original_blind_founder_sale_commission(self):
        founder, listing = self.make_blind_listing()

        platform_before = self.platform.credits

        place_founder_blind_bid(
            listing=listing,
            bidder=self.buyer,
            amount_credits=600,
        )

        self.assertEqual(AffiliateCommission.objects.count(), 0)

        self.expire(listing)

        result = close_founder_blind_listing(listing=listing)

        self.assertTrue(result["sold"])

        ledger = result["ledger_record"]
        earning = self.assert_commission(ledger, 600)

        founder.refresh_from_db()
        self.wallet.refresh_from_db()
        self.platform.refresh_from_db()

        self.assertEqual(founder.owner_root_id, self.buyer.pk)
        self.assertEqual(self.wallet.credits, 1_400)
        self.assertEqual(
            self.platform.credits,
            platform_before + 600,
        )

        replay = record_original_founder_sale(ledger)

        self.assertEqual(replay.pk, earning.pk)
        self.assertEqual(AffiliateCommission.objects.count(), 1)

    def test_unsold_blind_listing_earns_nothing(self):
        founder, listing = self.make_blind_listing()

        self.expire(listing)

        result = close_founder_blind_listing(listing=listing)

        founder.refresh_from_db()

        self.assertFalse(result["sold"])
        self.assertEqual(
            founder.status,
            FounderAccount.STATUS_TREASURY,
        )
        self.assertEqual(AffiliateCommission.objects.count(), 0)

        self.assert_no_payout()

    def test_reserved_credit_vending_uses_actual_sale_not_budget(self):
        platform_before = self.platform.credits

        reservation = create_founder_vending_reservation(
            purchaser=self.buyer,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        self.wallet.refresh_from_db()

        self.assertEqual(self.wallet.credits, 50_000)
        self.assertEqual(AffiliateCommission.objects.count(), 0)

        purchase = purchase_founder_vending_reservation(
            purchaser=self.buyer,
            cart_item_id=reservation["item"].pk,
        )

        self.assertTrue(purchase["purchased"])
        self.assertEqual(purchase["sale_price_credits"], 46_500)
        self.assertEqual(purchase["refund_credits"], 3_500)

        ledger = FounderOwnershipLedger.objects.get(
            buyer_root=self.buyer,
            transfer_type=(
                FounderOwnershipLedger.TRANSFER_TREASURY_RELEASE
            ),
        )

        earning = self.assert_commission(ledger, 46_500)

        self.assertEqual(
            earning.commission_credits,
            Decimal("4650.00"),
        )

        before = WalletTransaction.objects.count()

        repeated = purchase_founder_vending_reservation(
            purchaser=self.buyer,
            cart_item_id=reservation["item"].pk,
        )

        self.assertTrue(repeated["already_purchased"])
        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertEqual(WalletTransaction.objects.count(), before)

        self.wallet.refresh_from_db()
        self.platform.refresh_from_db()

        self.assertEqual(self.wallet.credits, 53_500)

        self.assertEqual(
            self.platform.credits,
            platform_before + 46_500,
        )

        self.assert_no_payout()

    def test_external_founder_payment_accrues_once_without_wallet_charge(
        self,
    ):
        cart = FounderCart.objects.create(
            purchaser=self.buyer,
        )

        founder = FounderAccount.objects.create(
            handle="xpay",
            status=FounderAccount.STATUS_RESERVED,
        )

        intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="settled",
            amount="10.00",
            currency="USD",
            settlement_source=PaymentIntent.SETTLEMENT_BTCPAY,
            settlement_reference="",
            btcpay_invoice_id="synthetic-affiliate-founder-invoice",
            metadata={
                "founder_cart_item_id": 0,
                "wanted_handle": "xpay",
                "list_price_credits": 200,
                "payment_method": "btc",
            },
            paid_at=timezone.now(),
        )

        item = FounderCartItem.objects.create(
            cart=cart,
            wanted_handle="xpay",
            budget_credits=215,
            list_price_credits=200,
            payment_method=FounderCartItem.PAYMENT_BTC,
            payment_intent=intent,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=(
                timezone.now() + timedelta(hours=1)
            ),
        )

        intent.metadata = {
            "founder_cart_item_id": item.pk,
            "wanted_handle": "xpay",
            "list_price_credits": 200,
            "payment_method": "btc",
        }

        intent.save(update_fields=["metadata", "updated_at"])

        before = WalletTransaction.objects.count()
        balance_before = self.wallet.credits

        fulfilled, created = fulfill_payment_intent(intent.pk)

        self.assertTrue(created)
        self.assertEqual(fulfilled.status, "fulfilled")

        founder.refresh_from_db()
        item.refresh_from_db()

        self.assertEqual(founder.owner_root_id, self.buyer.pk)
        self.assertEqual(item.status, FounderCartItem.STATUS_PURCHASED)

        ledger = FounderOwnershipLedger.objects.get(
            founder_account=founder,
            buyer_root=self.buyer,
        )

        self.assertEqual(ledger.wallet_transaction_ids, [])

        self.assert_commission(ledger, 200)

        repeated, repeated_created = fulfill_payment_intent(intent.pk)

        self.assertFalse(repeated_created)
        self.assertEqual(repeated.pk, fulfilled.pk)

        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertEqual(WalletTransaction.objects.count(), before)

        self.wallet.refresh_from_db()

        self.assertEqual(self.wallet.credits, balance_before)
        self.assert_no_payout()

    def test_completed_founder_purchase_not_backfilled_on_retry(self):
        reservation = create_founder_vending_reservation(
            purchaser=self.buyer,
            wanted_handle="zoe",
            budget_credits=50_000,
        )

        with override_settings(
            FANZ_AFFILIATE_ACCRUAL_ENABLED=False,
        ):
            purchase = purchase_founder_vending_reservation(
                purchaser=self.buyer,
                cart_item_id=reservation["item"].pk,
            )

        self.assertTrue(purchase["purchased"])
        self.assertEqual(AffiliateCommission.objects.count(), 0)

        repeated = purchase_founder_vending_reservation(
            purchaser=self.buyer,
            cart_item_id=reservation["item"].pk,
        )

        self.assertTrue(repeated["already_purchased"])
        self.assertEqual(AffiliateCommission.objects.count(), 0)

        self.assert_no_payout()
