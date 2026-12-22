from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections, transaction
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)

from .affiliate_commissions import (
    AffiliateAccountingError,
    _record_verified_event,
    _record_verified_reversal,
    affiliate_ledger_totals,
    completed_week_cutoff,
    settle_affiliate_week,
)
from .affiliate_presentation import wallet_affiliate_summary
from .models import (
    AffiliateCommission,
    AffiliateCommissionReversal,
    AffiliatePayoutAllocation,
    AffiliateWeeklyPayout,
    BidWallet,
    WalletTransaction,
)
from .utils import get_system_wallet


class EventAccountingFixture:

    def setUp(self):
        super().setUp()

        User = get_user_model()

        self.affiliate = User.objects.create_user(
            username="allocation-affiliate",
        )
        self.customer = User.objects.create_user(
            username="allocation-customer",
        )
        self.staff = User.objects.create_user(
            username="allocation-staff",
            is_staff=True,
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.affiliate,
        )
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        customer_wallet, _ = BidWallet.objects.get_or_create(
            user=self.customer,
        )
        customer_wallet.referred_by = self.affiliate
        customer_wallet.save(update_fields=["referred_by"])

        self.treasury = get_system_wallet()
        self.treasury.credits = 1000
        self.treasury.save(update_fields=["credits"])

        self.cutoff = completed_week_cutoff()
        self.previous_cutoff = self.cutoff - timedelta(days=7)

        self.initial_transactions = WalletTransaction.objects.count()

    def record(self, source_id, credits, cutoff=None):
        with transaction.atomic():
            event = _record_verified_event(
                source_kind="credit_purchase",
                source_id=source_id,
                customer_id=self.customer.pk,
                source_credits=credits,
                node_commission_awarded=False,
            )

        AffiliateCommission.objects.filter(pk=event.pk).update(
            earned_at=(cutoff or self.cutoff) - timedelta(hours=1),
        )

        event.refresh_from_db()

        return event

    def reverse(self, event, reference=None, reason=None, staff_id=None):
        return _record_verified_reversal(
            source_kind=event.source_kind,
            source_id=event.source_id,
            verification_reference=(
                reference or f"verified-test:{event.source_id}"
            ),
            reason=reason or "Synthetic exceptional reversal",
            verified_by_id=(
                self.staff.pk if staff_id is None else staff_id
            ),
        )

    def assert_balances(self, paid):
        self.wallet.refresh_from_db()
        self.treasury.refresh_from_db()

        self.assertEqual(self.wallet.credits, paid)
        self.assertEqual(self.treasury.credits, 1000 - paid)

    def allocations(self, payout):
        return dict(
            payout.allocations.values_list(
                "commission_id",
                "amount_credits",
            )
        )

    def assert_summary(self, paid, pending):
        summary = wallet_affiliate_summary(self.affiliate)

        self.assertFalse(summary["review_required"])
        self.assertEqual(summary["paid"], paid)
        self.assertEqual(summary["pending"], Decimal(pending))


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
    FANZ_AFFILIATE_REVERSAL_ENABLED=True,
    FANZ_AFFILIATE_PRESENTATION_ENABLED=True,
)
class AffiliateEventAccountingTests(
    EventAccountingFixture,
    TestCase,
):

    def test_fifo_fractional_allocations_and_retry(self):
        first = self.record(1, 19, self.previous_cutoff)

        payout = settle_affiliate_week(
            self.affiliate.pk,
            cutoff=self.previous_cutoff,
        )

        self.assertEqual(payout.amount_credits, 1)
        self.assertEqual(
            self.allocations(payout),
            {first.pk: Decimal("1.00")},
        )

        second = self.record(2, 1)

        next_payout = settle_affiliate_week(self.affiliate.pk)

        self.assertEqual(next_payout.amount_credits, 1)
        self.assertEqual(
            self.allocations(next_payout),
            {
                first.pk: Decimal("0.90"),
                second.pk: Decimal("0.10"),
            },
        )

        repeated = settle_affiliate_week(self.affiliate.pk)

        self.assertEqual(repeated.pk, next_payout.pk)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 2)
        self.assertEqual(AffiliatePayoutAllocation.objects.count(), 3)

        self.assert_balances(2)
        self.assert_summary(2, "0.00")

    def test_unpaid_reversal_cancels_only_identified_event(self):
        event = self.record(1, 100)
        unrelated = self.record(2, 20)

        reversal = self.reverse(event)

        self.assertEqual(reversal.paid_credits, Decimal("0.00"))
        self.assertEqual(
            reversal.cancelled_credits,
            Decimal("10.00"),
        )

        self.assert_balances(0)
        self.assertEqual(
            WalletTransaction.objects.count(),
            self.initial_transactions,
        )
        self.assert_summary(0, "2.00")

        payout = settle_affiliate_week(self.affiliate.pk)

        self.assertEqual(payout.amount_credits, 2)
        self.assertEqual(
            self.allocations(payout),
            {unrelated.pk: Decimal("2.00")},
        )

        self.assert_balances(2)
        self.assert_summary(2, "0.00")

    def test_partial_reversal_preserves_paid_portion(self):
        event = self.record(1, 19, self.previous_cutoff)

        first = settle_affiliate_week(
            self.affiliate.pk,
            cutoff=self.previous_cutoff,
        )

        self.assertEqual(first.amount_credits, 1)

        reversal = self.reverse(event)

        self.assertEqual(reversal.paid_credits, Decimal("1.00"))
        self.assertEqual(
            reversal.cancelled_credits,
            Decimal("0.90"),
        )

        self.assert_balances(1)
        self.assert_summary(1, "0.00")

        unrelated = self.record(2, 10)

        payout = settle_affiliate_week(self.affiliate.pk)

        self.assertEqual(
            self.allocations(payout),
            {unrelated.pk: Decimal("1.00")},
        )

        self.assert_balances(2)
        self.assert_summary(2, "0.00")

    def test_fully_paid_reversal_has_no_clawback(self):
        event = self.record(1, 100, self.previous_cutoff)

        settle_affiliate_week(
            self.affiliate.pk,
            cutoff=self.previous_cutoff,
        )

        before = WalletTransaction.objects.count()

        reversal = self.reverse(event)

        self.assertEqual(reversal.paid_credits, Decimal("10.00"))
        self.assertEqual(
            reversal.cancelled_credits,
            Decimal("0.00"),
        )

        self.assertEqual(WalletTransaction.objects.count(), before)

        self.assertIsNone(settle_affiliate_week(self.affiliate.pk))

        self.assert_balances(10)
        self.assert_summary(10, "0.00")

    def test_reversal_idempotency_and_conflicting_evidence(self):
        first = self.record(1, 100)
        second = self.record(2, 20)

        reversal = self.reverse(first)
        replay = self.reverse(first)

        self.assertEqual(reversal.pk, replay.pk)
        self.assertEqual(
            reversal.verified_by_id_snapshot,
            self.staff.pk,
        )

        with self.assertRaises(AffiliateAccountingError):
            self.reverse(first, reference="conflicting-reference")

        with self.assertRaises(AffiliateAccountingError):
            self.reverse(
                second,
                reference=reversal.verification_reference,
            )

        self.assertEqual(
            AffiliateCommissionReversal.objects.count(),
            1,
        )

        # Accrual replay must never recreate a reversed earning.
        with transaction.atomic():
            replay_event = _record_verified_event(
                source_kind="credit_purchase",
                source_id=first.source_id,
                customer_id=self.customer.pk,
                source_credits=100,
                node_commission_awarded=False,
            )

        self.assertEqual(replay_event.pk, first.pk)
        self.assertEqual(AffiliateCommission.objects.count(), 2)
        self.assert_summary(0, "2.00")
        self.assert_balances(0)

    def test_reversal_flag_and_staff_verification(self):
        event = self.record(1, 100)

        with override_settings(
            FANZ_AFFILIATE_REVERSAL_ENABLED=False,
        ):
            self.assertIsNone(self.reverse(event))

        with self.assertRaises(AffiliateAccountingError):
            self.reverse(event, staff_id=self.customer.pk)

        with self.assertRaises(AffiliateAccountingError):
            _record_verified_reversal(
                source_kind="credit_purchase",
                source_id=99999999,
                verification_reference="unknown-event",
                reason="Synthetic missing event",
                verified_by_id=self.staff.pk,
            )

        self.assertEqual(
            AffiliateCommissionReversal.objects.count(),
            0,
        )
        self.assert_summary(0, "10.00")

    def synthetic_payout(self, amount):
        payment = WalletTransaction.objects.create(
            sender=self.treasury,
            receiver=self.wallet,
            amount=Decimal(amount),
            transaction_type="commission",
            reference="Synthetic invalid ledger fixture",
        )

        return AffiliateWeeklyPayout.objects.create(
            affiliate=self.affiliate,
            affiliate_id_snapshot=self.affiliate.pk,
            week_end=self.previous_cutoff,
            amount_credits=amount,
            payment_transaction=payment,
        )

    def test_legacy_payout_without_allocations_fails_closed(self):
        event = self.record(1, 100, self.previous_cutoff)

        self.synthetic_payout(1)

        before = WalletTransaction.objects.count()

        with self.assertRaises(AffiliateAccountingError):
            settle_affiliate_week(self.affiliate.pk)

        with self.assertRaises(AffiliateAccountingError):
            self.reverse(event)

        summary = wallet_affiliate_summary(self.affiliate)

        self.assertTrue(summary["review_required"])
        self.assertIsNone(summary["pending"])
        self.assertEqual(summary["paid"], 1)

        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)
        self.assertEqual(WalletTransaction.objects.count(), before)
        self.assert_balances(0)

    def test_overallocated_event_fails_closed(self):
        event = self.record(1, 10, self.previous_cutoff)
        payout = self.synthetic_payout(2)

        AffiliatePayoutAllocation.objects.create(
            payout=payout,
            commission=event,
            amount_credits=Decimal("2.00"),
        )

        with self.assertRaises(AffiliateAccountingError):
            settle_affiliate_week(self.affiliate.pk)

        with self.assertRaises(AffiliateAccountingError):
            self.reverse(event)

        summary = wallet_affiliate_summary(self.affiliate)

        self.assertTrue(summary["review_required"])
        self.assertIsNone(summary["pending"])
        self.assert_balances(0)

    def test_failed_allocation_write_rolls_back_transfer(self):
        event = self.record(1, 100)

        with patch.object(
            AffiliatePayoutAllocation.objects,
            "bulk_create",
            side_effect=RuntimeError("Synthetic allocation failure"),
        ):
            with self.assertRaises(RuntimeError):
                settle_affiliate_week(self.affiliate.pk)

        self.assert_balances(0)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assertEqual(AffiliatePayoutAllocation.objects.count(), 0)
        self.assertEqual(
            WalletTransaction.objects.count(),
            self.initial_transactions,
        )

        self.assert_summary(0, "10.00")

        payout = settle_affiliate_week(self.affiliate.pk)

        self.assertEqual(
            self.allocations(payout),
            {event.pk: Decimal("10.00")},
        )

        self.assert_balances(10)
        self.assert_summary(10, "0.00")


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
    FANZ_AFFILIATE_REVERSAL_ENABLED=True,
    FANZ_AFFILIATE_PRESENTATION_ENABLED=True,
)
class AffiliateEventAccountingConcurrencyTests(
    EventAccountingFixture,
    TransactionTestCase,
):

    def race(self, first, second):
        barrier = Barrier(2)

        def worker(operation):
            close_old_connections()

            try:
                barrier.wait(timeout=10)
                return operation()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(worker, operation)
                for operation in (first, second)
            ]

            return [future.result(timeout=30) for future in futures]

    @skipUnlessDBFeature("has_select_for_update")
    def test_settlement_races_full_reversal(self):
        event = self.record(1, 100)

        def settle():
            payout = settle_affiliate_week(self.affiliate.pk)
            return payout.pk if payout else None

        payout_id, reversal_id = self.race(
            settle,
            lambda: self.reverse(event).pk,
        )

        reversal = AffiliateCommissionReversal.objects.get(
            pk=reversal_id,
        )

        if payout_id is None:
            self.assertEqual(reversal.paid_credits, Decimal("0.00"))
            self.assertEqual(
                reversal.cancelled_credits,
                Decimal("10.00"),
            )
            self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
            self.assert_balances(0)
            self.assert_summary(0, "0.00")
        else:
            self.assertEqual(reversal.paid_credits, Decimal("10.00"))
            self.assertEqual(
                reversal.cancelled_credits,
                Decimal("0.00"),
            )
            self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)
            self.assert_balances(10)
            self.assert_summary(10, "0.00")

        self.assertEqual(
            AffiliateCommissionReversal.objects.count(),
            1,
        )

    @skipUnlessDBFeature("has_select_for_update")
    def test_fractional_settlement_races_partial_reversal(self):
        first = self.record(1, 19, self.previous_cutoff)

        settle_affiliate_week(
            self.affiliate.pk,
            cutoff=self.previous_cutoff,
        )

        second = self.record(2, 1)

        def settle():
            payout = settle_affiliate_week(self.affiliate.pk)
            return payout.pk if payout else None

        payout_id, reversal_id = self.race(
            settle,
            lambda: self.reverse(first).pk,
        )

        reversal = AffiliateCommissionReversal.objects.get(
            pk=reversal_id,
        )

        if payout_id is None:
            self.assertEqual(reversal.paid_credits, Decimal("1.00"))
            self.assertEqual(
                reversal.cancelled_credits,
                Decimal("0.90"),
            )
            self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)
            self.assert_balances(1)
            self.assert_summary(1, "0.10")
        else:
            payout = AffiliateWeeklyPayout.objects.get(pk=payout_id)

            self.assertEqual(
                self.allocations(payout),
                {
                    first.pk: Decimal("0.90"),
                    second.pk: Decimal("0.10"),
                },
            )

            self.assertEqual(reversal.paid_credits, Decimal("1.90"))
            self.assertEqual(
                reversal.cancelled_credits,
                Decimal("0.00"),
            )

            self.assert_balances(2)
            self.assert_summary(2, "0.00")

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_duplicate_reversals_record_once(self):
        event = self.record(1, 100)

        first, second = self.race(
            lambda: self.reverse(event).pk,
            lambda: self.reverse(event).pk,
        )

        self.assertEqual(first, second)
        self.assertEqual(
            AffiliateCommissionReversal.objects.count(),
            1,
        )
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assert_balances(0)
        self.assert_summary(0, "0.00")
