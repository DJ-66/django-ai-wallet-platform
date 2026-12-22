from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.db import transaction
from django.test import TestCase, override_settings

from .affiliate_commissions import (
    _record_verified_event,
    preview_affiliate_week,
)
from .models import (
    AffiliateCommission,
    AffiliatePayoutAllocation,
    AffiliateWeeklyPayout,
    BidWallet,
    WalletTransaction,
)
from .tests_affiliate_event_accounting import EventAccountingFixture


@override_settings(
    FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
    FANZ_AFFILIATE_SETTLEMENT_ENABLED=False,
    FANZ_AFFILIATE_REVERSAL_ENABLED=True,
    FANZ_AFFILIATE_PRESENTATION_ENABLED=True,
    FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=False,
    FANZ_AFFILIATE_SCHEDULER_ENABLED=False,
)
class AffiliateWeeklyCommandTests(
    EventAccountingFixture,
    TestCase,
):

    def run_command(self, *args):
        output = StringIO()

        call_command(
            "settle_affiliate_commissions",
            *args,
            stdout=output,
        )

        return output.getvalue()

    def cutoff_args(self):
        return (
            "--cutoff",
            self.cutoff.date().isoformat(),
        )

    def assert_no_transfer(self):
        self.assert_balances(0)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assertEqual(AffiliatePayoutAllocation.objects.count(), 0)
        self.assertEqual(
            WalletTransaction.objects.count(),
            self.initial_transactions,
        )

    def test_default_dry_run_with_flags_disabled(self):
        self.record(1, 100)
        wallets = BidWallet.objects.count()

        result = self.run_command()

        self.assertIn("MODE: DRY RUN", result)
        self.assertIn("PLANNED TOTAL: 10 CR", result)
        self.assertIn("DRY RUN COMPLETE: NO TRANSFERS", result)

        self.assertEqual(BidWallet.objects.count(), wallets)
        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
        FANZ_AFFILIATE_SCHEDULER_ENABLED=True,
    )
    def test_default_dry_run_even_with_all_gates_enabled(self):
        self.record(1, 100)

        for args in ((), ("--dry-run",), ("--scheduled",)):
            with self.subTest(args=args):
                result = self.run_command(*args)

                self.assertIn("MODE: DRY RUN", result)
                self.assertIn("PLANNED TOTAL: 10 CR", result)
                self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_apply_requires_settlement_gate(self):
        self.record(1, 100)

        with self.assertRaises(CommandError):
            self.run_command("--apply", *self.cutoff_args())

        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
    )
    def test_apply_requires_weekly_apply_gate(self):
        self.record(1, 100)

        with self.assertRaises(CommandError):
            self.run_command("--apply", *self.cutoff_args())

        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_manual_apply_requires_valid_explicit_monday(self):
        self.record(1, 100)

        invalid = [
            ("--apply",),
            ("--apply", "--cutoff", "invalid-date"),
            (
                "--apply", "--cutoff",
                (self.cutoff + timedelta(days=1)).date().isoformat(),
            ),
            (
                "--apply", "--cutoff",
                (self.cutoff + timedelta(days=7)).date().isoformat(),
            ),
        ]

        for args in invalid:
            with self.subTest(args=args):
                with self.assertRaises(CommandError):
                    self.run_command(*args)

                self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_manual_apply_and_idempotent_replay(self):
        event = self.record(1, 100)

        result = self.run_command(
            "--apply",
            *self.cutoff_args(),
        )

        self.assertIn("MODE: APPLY", result)
        self.assertIn("SETTLEMENT COMPLETE: 1 receipts", result)

        payout = AffiliateWeeklyPayout.objects.get()

        self.assertEqual(payout.week_end, self.cutoff)
        self.assertEqual(payout.amount_credits, 10)
        self.assertEqual(
            self.allocations(payout),
            {event.pk: Decimal("10.00")},
        )

        repeated = self.run_command(
            "--apply",
            *self.cutoff_args(),
        )

        self.assertIn("status=already_settled", repeated)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)
        self.assertEqual(AffiliatePayoutAllocation.objects.count(), 1)
        self.assert_balances(10)

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_batch_insufficient_treasury_blocks_all_transfers(self):
        self.record(1, 60)

        User = get_user_model()

        other = User.objects.create_user(
            username="weekly-other-affiliate",
        )
        customer = User.objects.create_user(
            username="weekly-other-customer",
        )

        other_wallet, _ = BidWallet.objects.get_or_create(
            user=other,
        )
        other_wallet.credits = 0
        other_wallet.save(update_fields=["credits"])

        customer_wallet, _ = BidWallet.objects.get_or_create(
            user=customer,
        )
        customer_wallet.referred_by = other
        customer_wallet.save(update_fields=["referred_by"])

        with transaction.atomic():
            event = _record_verified_event(
                source_kind="credit_purchase",
                source_id=2,
                customer_id=customer.pk,
                source_credits=60,
                node_commission_awarded=False,
            )

        AffiliateCommission.objects.filter(pk=event.pk).update(
            earned_at=self.cutoff - timedelta(hours=1),
        )

        self.treasury.credits = 10
        self.treasury.save(update_fields=["credits"])

        before = WalletTransaction.objects.count()

        with self.assertRaisesMessage(
            CommandError,
            "Treasury insufficient",
        ):
            self.run_command("--apply", *self.cutoff_args())

        self.wallet.refresh_from_db()
        other_wallet.refresh_from_db()
        self.treasury.refresh_from_db()

        self.assertEqual(self.wallet.credits, 0)
        self.assertEqual(other_wallet.credits, 0)
        self.assertEqual(self.treasury.credits, 10)
        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 0)
        self.assertEqual(WalletTransaction.objects.count(), before)

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_scheduled_apply_requires_scheduler_gate(self):
        self.record(1, 100)

        with self.assertRaisesMessage(CommandError, "scheduler gate"):
            self.run_command("--scheduled", "--apply")

        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
        FANZ_AFFILIATE_SCHEDULER_ENABLED=True,
    )
    def test_scheduled_mode_rejects_manual_cutoff_and_non_monday(self):
        self.record(1, 100)

        with self.assertRaises(CommandError):
            self.run_command(
                "--scheduled",
                "--apply",
                *self.cutoff_args(),
            )

        with patch(
            "auctions.management.commands."
            "settle_affiliate_commissions.timezone.now",
            return_value=self.cutoff + timedelta(days=1),
        ):
            with self.assertRaisesMessage(
                CommandError,
                "Mondays only",
            ):
                self.run_command("--scheduled", "--apply")

        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
        FANZ_AFFILIATE_SCHEDULER_ENABLED=True,
    )
    def test_scheduled_monday_apply_and_replay(self):
        self.record(1, 100)

        with patch(
            "auctions.management.commands."
            "settle_affiliate_commissions.timezone.now",
            return_value=self.cutoff + timedelta(minutes=1),
        ):
            result = self.run_command("--scheduled", "--apply")

            self.assertIn("SETTLEMENT COMPLETE: 1 receipts", result)

            repeated = self.run_command("--scheduled", "--apply")

            self.assertIn("status=already_settled", repeated)

        payout = AffiliateWeeklyPayout.objects.get()

        self.assertEqual(payout.week_end, self.cutoff)
        self.assertEqual(payout.amount_credits, 10)
        self.assert_balances(10)

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_stale_preview_stops_before_wallet_transfer(self):
        self.record(1, 100)

        stale_preview = preview_affiliate_week(
            self.affiliate.pk,
            cutoff=self.cutoff,
        )

        stale_preview["amount_credits"] = 9

        with patch(
            "auctions.management.commands."
            "settle_affiliate_commissions.preview_affiliate_week",
            return_value=stale_preview,
        ):
            with self.assertRaisesMessage(
                CommandError,
                "preview changed",
            ):
                self.run_command("--apply", *self.cutoff_args())

        self.assert_no_transfer()

    @override_settings(
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
        FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED=True,
    )
    def test_unreconciled_ledger_blocks_preview_and_apply(self):
        self.record(1, 100, self.previous_cutoff)

        payment = WalletTransaction.objects.create(
            sender=self.treasury,
            receiver=self.wallet,
            amount=Decimal("1.00"),
            transaction_type="commission",
            reference="Synthetic incomplete payout",
        )

        # Deliberately omit allocation evidence.
        AffiliateWeeklyPayout.objects.create(
            affiliate=self.affiliate,
            affiliate_id_snapshot=self.affiliate.pk,
            week_end=self.previous_cutoff,
            amount_credits=1,
            payment_transaction=payment,
        )

        before = WalletTransaction.objects.count()

        with self.assertRaisesMessage(
            CommandError,
            "Ledger review required",
        ):
            self.run_command()

        with self.assertRaisesMessage(
            CommandError,
            "Ledger review required",
        ):
            self.run_command("--apply", *self.cutoff_args())

        self.assertEqual(AffiliateWeeklyPayout.objects.count(), 1)
        self.assertEqual(WalletTransaction.objects.count(), before)
        self.assert_balances(0)

    def test_preview_excludes_current_week_and_preserves_fraction(self):
        self.record(1, 19)
        current = self.record(2, 100)

        AffiliateCommission.objects.filter(pk=current.pk).update(
            earned_at=self.cutoff + timedelta(minutes=1),
        )

        result = self.run_command()

        self.assertIn("PLANNED TOTAL: 1 CR", result)
        self.assertIn("carry=0.90 CR", result)
        self.assert_no_transfer()

    def test_preview_excludes_reversed_unpaid_earnings(self):
        reversed_event = self.record(1, 100)

        self.reverse(reversed_event)
        self.record(2, 30)

        result = self.run_command()

        self.assertIn("PLANNED TOTAL: 3 CR", result)
        self.assert_no_transfer()
