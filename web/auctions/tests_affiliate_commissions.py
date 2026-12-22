from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .affiliate_commissions import (
    AffiliateAccountingError,
    _record_verified_event,
    commission_amount,
    completed_week_cutoff,
    settle_affiliate_week,
)
from .models import (
    AffiliateCommission,
    AffiliateWeeklyPayout,
    BidWallet,
    WalletTransaction,
)
from .utils import get_system_wallet


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
)
class AffiliateCommissionTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.parent = User.objects.create_user(username="aff-parent")
        self.affiliate = User.objects.create_user(username="aff-direct")
        self.customer = User.objects.create_user(username="aff-customer")

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.affiliate,
        )
        self.wallet.credits = 0
        self.wallet.referred_by = self.parent
        self.wallet.save()

        self.customer_wallet, _ = BidWallet.objects.get_or_create(
            user=self.customer,
        )
        self.customer_wallet.referred_by = self.affiliate
        self.customer_wallet.save()

        self.treasury = get_system_wallet()
        self.treasury.credits = 1000
        self.treasury.save(update_fields=["credits"])

        self.cutoff = completed_week_cutoff()

    def record(
        self, kind="credit_purchase", source_id=1,
        credits=101, node_paid=False,
    ):
        return _record_verified_event(
            source_kind=kind,
            source_id=source_id,
            customer_id=self.customer.pk,
            source_credits=credits,
            node_commission_awarded=node_paid,
        )

    def date_earning(self, earning, cutoff):
        AffiliateCommission.objects.filter(
            pk=earning.pk,
        ).update(earned_at=cutoff - timedelta(hours=1))

    def test_commission_rates(self):
        self.assertEqual(
            commission_amount("credit_purchase", 101),
            Decimal("10.10"),
        )
        self.assertEqual(
            commission_amount("founder_sale", 5000),
            Decimal("500.00"),
        )
        for charge in (3, 5):
            self.assertEqual(
                commission_amount("autopost_publication", charge),
                Decimal("1.00"),
            )

    def test_ineligible_sources_rejected(self):
        for kind, amount in [
            ("p2p_resale", 1000),
            ("signup_bonus", 50),
            ("tip", 10),
            ("autopost_publication", 0),
            ("autopost_publication", 4),
            ("credit_purchase", -10),
        ]:
            with self.subTest(kind=kind, amount=amount):
                with self.assertRaises(ValueError):
                    commission_amount(kind, amount)

    def test_direct_referral_only(self):
        earning = self.record()
        self.assertEqual(earning.affiliate_id, self.affiliate.pk)
        self.assertEqual(earning.customer_id, self.customer.pk)
        self.assertFalse(AffiliateCommission.objects.filter(
            affiliate=self.parent,
        ).exists())

    def test_duplicate_events_do_not_accrue_twice(self):
        first = self.record()
        self.assertEqual(self.record().pk, first.pk)
        self.assertEqual(AffiliateCommission.objects.count(), 1)

        with self.assertRaises(AffiliateAccountingError):
            self.record(credits=200)

    def test_distinct_event_types_qualify_separately(self):
        self.record()
        self.record("founder_sale", credits=1000)
        self.record("autopost_publication", credits=3)
        self.assertEqual(AffiliateCommission.objects.count(), 3)

    def test_node_compensation_excluded(self):
        self.assertIsNone(self.record(node_paid=True))
        self.assertEqual(AffiliateCommission.objects.count(), 0)

    def test_unreferred_and_self_referred_excluded(self):
        for referrer in (None, self.customer):
            self.customer_wallet.referred_by = referrer
            self.customer_wallet.save(update_fields=["referred_by"])
            self.assertIsNone(self.record())

    def test_existing_attribution_preserved(self):
        earning = self.record()
        self.customer_wallet.referred_by = self.parent
        self.customer_wallet.save(update_fields=["referred_by"])
        replay = self.record()
        self.assertEqual(replay.pk, earning.pk)
        self.assertEqual(replay.affiliate_id, self.affiliate.pk)

    def test_accrual_without_payment(self):
        self.record()
        self.wallet.refresh_from_db()
        self.treasury.refresh_from_db()
        self.assertEqual(self.wallet.credits, 0)
        self.assertEqual(self.treasury.credits, 1000)

    def test_weekly_payout_and_duplicate_protection(self):
        earning = self.record(credits=120)
        self.date_earning(earning, self.cutoff)

        # Current-week earnings must remain pending.
        self.record(source_id=2, credits=100)

        payout = settle_affiliate_week(self.affiliate.pk)
        self.assertEqual(payout.amount_credits, 12)

        repeated = settle_affiliate_week(self.affiliate.pk)
        self.assertEqual(repeated.pk, payout.pk)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)

        payment = payout.payment_transaction
        self.assertEqual(payment.sender_id, self.treasury.pk)
        self.assertEqual(payment.receiver_id, self.wallet.pk)
        self.assertEqual(payment.amount, Decimal("12.00"))
        self.assertEqual(payment.transaction_type, "commission")

        self.wallet.refresh_from_db()
        self.treasury.refresh_from_db()
        self.assertEqual(self.wallet.credits, 12)
        self.assertEqual(self.treasury.credits, 988)

    def test_fractional_carry_forward(self):
        previous_cutoff = self.cutoff - timedelta(days=7)

        first = self.record(credits=19)
        self.date_earning(first, previous_cutoff)

        first_payout = settle_affiliate_week(
            self.affiliate.pk, cutoff=previous_cutoff,
        )
        self.assertEqual(first_payout.amount_credits, 1)

        second = self.record(source_id=2, credits=1)
        self.date_earning(second, self.cutoff)

        next_payout = settle_affiliate_week(self.affiliate.pk)
        self.assertEqual(next_payout.amount_credits, 1)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 2)

    def test_insufficient_treasury_preserves_earnings(self):
        earning = self.record(credits=1000)
        self.date_earning(earning, self.cutoff)

        self.treasury.credits = 1
        self.treasury.save(update_fields=["credits"])
        before = WalletTransaction.objects.count()

        with self.assertRaises(AffiliateAccountingError):
            settle_affiliate_week(self.affiliate.pk)

        self.wallet.refresh_from_db()
        self.treasury.refresh_from_db()

        self.assertEqual(self.wallet.credits, 0)
        self.assertEqual(self.treasury.credits, 1)
        self.assertEqual(AffiliateCommission.objects.count(), 1)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assertEqual(WalletTransaction.objects.count(), before)

    def test_future_settlement_rejected(self):
        with self.assertRaises(ValueError):
            settle_affiliate_week(
                self.affiliate.pk,
                cutoff=self.cutoff + timedelta(days=7),
            )

    @override_settings(FANZ_AFFILIATE_ACCRUAL_ENABLED=False)
    def test_accrual_disabled(self):
        self.assertIsNone(self.record())
        self.assertEqual(AffiliateCommission.objects.count(), 0)

    @override_settings(FANZ_AFFILIATE_SETTLEMENT_ENABLED=False)
    def test_settlement_disabled(self):
        earning = self.record()
        self.date_earning(earning, self.cutoff)
        self.assertIsNone(settle_affiliate_week(self.affiliate.pk))
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
