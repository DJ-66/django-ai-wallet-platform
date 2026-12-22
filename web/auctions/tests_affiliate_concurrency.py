from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import (
    close_old_connections,
    connections,
    transaction,
)
from django.test import (
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)

from .affiliate_commissions import (
    _record_verified_event,
    completed_week_cutoff,
    settle_affiliate_week,
)
from .models import (
    AffiliateCommission,
    AffiliateWeeklyPayout,
    BidWallet,
)
from .utils import get_system_wallet


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
)
class AffiliateConcurrencyTests(TransactionTestCase):

    def setUp(self):
        User = get_user_model()

        affiliate = User.objects.create_user(
            username="concurrent-affiliate",
        )

        self.customer = User.objects.create_user(
            username="concurrent-customer",
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=affiliate,
        )
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        customer_wallet, _ = BidWallet.objects.get_or_create(
            user=self.customer,
        )
        customer_wallet.referred_by = affiliate
        customer_wallet.save(update_fields=["referred_by"])

        self.affiliate_id = affiliate.pk

        self.treasury = get_system_wallet()
        self.treasury.credits = 100
        self.treasury.save(update_fields=["credits"])

    def record(self):
        with transaction.atomic():
            return _record_verified_event(
                source_kind="credit_purchase",
                source_id=909,
                customer_id=self.customer.pk,
                source_credits=100,
                node_commission_awarded=False,
            ).pk

    def concurrent(self, operation):
        barrier = Barrier(2)

        def worker():
            close_old_connections()

            try:
                barrier.wait(timeout=10)
                return operation()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(worker)
                for _ in range(2)
            ]

            return [
                future.result(timeout=30)
                for future in futures
            ]

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_accrual_creates_one_commission(self):
        first, second = self.concurrent(self.record)

        self.assertEqual(first, second)
        self.assertEqual(AffiliateCommission.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_weekly_transfers_pay_once(self):
        earning = self.record()

        AffiliateCommission.objects.filter(pk=earning).update(
            earned_at=completed_week_cutoff() - timedelta(hours=1),
        )

        def settle():
            return settle_affiliate_week(self.affiliate_id).pk

        first, second = self.concurrent(settle)

        self.assertEqual(first, second)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)

        self.wallet.refresh_from_db()
        self.treasury.refresh_from_db()

        self.assertEqual(self.wallet.credits, 10)
        self.assertEqual(self.treasury.credits, 90)
