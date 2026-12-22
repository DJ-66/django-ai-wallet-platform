"""Dry-run-first, independently gated weekly affiliate settlement."""

from datetime import date, datetime, time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from auctions.affiliate_commissions import (
    AffiliateAccountingError,
    PARAGUAY,
    preview_affiliate_week,
    settle_affiliate_week,
    validate_affiliate_cutoff,
)
from auctions.models import (
    AffiliateCommission,
    AffiliateWeeklyPayout,
    BidWallet,
)
from auctions.utils import SYSTEM_WALLET_USERNAME


class Command(BaseCommand):
    help = (
        "Preview weekly affiliate commissions by default. "
        "Real settlement requires explicit apply authorization and gates."
    )

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group()

        modes.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview only; this is the default.",
        )
        modes.add_argument(
            "--apply",
            action="store_true",
            help="Transfer whole eligible credits if all gates pass.",
        )

        parser.add_argument(
            "--cutoff",
            help="Completed Monday, YYYY-MM-DD, America/Asuncion.",
        )
        parser.add_argument(
            "--scheduled",
            action="store_true",
            help="Use the latest completed week in scheduler mode.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        scheduled = options["scheduled"]
        cutoff_text = options["cutoff"]

        if scheduled and cutoff_text:
            raise CommandError(
                "Scheduled mode cannot use a manual cutoff."
            )

        if apply:
            if not getattr(
                settings, "FANZ_AFFILIATE_SETTLEMENT_ENABLED", False
            ):
                raise CommandError("Affiliate settlement is disabled.")

            if not getattr(
                settings, "FANZ_AFFILIATE_WEEKLY_APPLY_ENABLED", False
            ):
                raise CommandError("Weekly apply gate is disabled.")

            if scheduled:
                if not getattr(
                    settings, "FANZ_AFFILIATE_SCHEDULER_ENABLED", False
                ):
                    raise CommandError(
                        "Affiliate scheduler gate is disabled."
                    )

                local_now = timezone.localtime(
                    timezone.now(), PARAGUAY,
                )

                if local_now.weekday() != 0:
                    raise CommandError(
                        "Scheduled apply is allowed on Mondays only. "
                        "Use explicitly authorized manual catch-up."
                    )
            elif not cutoff_text:
                raise CommandError(
                    "Manual apply requires an explicit --cutoff."
                )

        try:
            cutoff = None

            if cutoff_text:
                day = date.fromisoformat(cutoff_text)

                if day.isoformat() != cutoff_text:
                    raise ValueError("Expected YYYY-MM-DD.")

                cutoff = datetime.combine(
                    day, time.min, tzinfo=PARAGUAY,
                )

            cutoff = validate_affiliate_cutoff(cutoff)

        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            f"MODE: {'APPLY' if apply else 'DRY RUN'}"
        )
        self.stdout.write(f"CUTOFF: {cutoff.isoformat()}")

        earning_ids = AffiliateCommission.objects.filter(
            earned_at__lt=cutoff,
        ).values_list("affiliate_id_snapshot", flat=True)

        payout_ids = AffiliateWeeklyPayout.objects.filter(
            week_end__lte=cutoff,
        ).values_list("affiliate_id_snapshot", flat=True)

        affiliate_ids = sorted(set(earning_ids) | set(payout_ids))

        plan = []
        errors = []

        for affiliate_id in affiliate_ids:
            try:
                preview = preview_affiliate_week(
                    affiliate_id, cutoff=cutoff,
                )

            except AffiliateAccountingError as exc:
                errors.append(affiliate_id)
                self.stdout.write(
                    f"REVIEW affiliate={affiliate_id}: {exc}"
                )
                continue

            self.stdout.write(
                f"affiliate={affiliate_id} "
                f"status={preview['status']} "
                f"amount={preview['amount_credits']} CR "
                f"carry={preview['carry_credits']} CR"
            )

            if preview["status"] == "ready":
                plan.append(
                    (affiliate_id, preview["amount_credits"])
                )

        total = sum(amount for _, amount in plan)

        treasury_balance = BidWallet.objects.filter(
            user__username=SYSTEM_WALLET_USERNAME,
        ).values_list("credits", flat=True).first()

        self.stdout.write(f"PLANNED RECIPIENTS: {len(plan)}")
        self.stdout.write(f"PLANNED TOTAL: {total} CR")
        self.stdout.write(f"TREASURY BALANCE: {treasury_balance}")

        if errors:
            raise CommandError(
                "Ledger review required. No transfers attempted."
            )

        if total and (
            treasury_balance is None
            or treasury_balance < total
        ):
            raise CommandError(
                "Treasury insufficient for planned settlement. "
                "No transfers attempted."
            )

        if not apply:
            self.stdout.write(
                "DRY RUN COMPLETE: NO TRANSFERS"
            )
            return

        confirmed_receipts = 0

        for affiliate_id, amount in plan:
            try:
                payout = settle_affiliate_week(
                    affiliate_id,
                    cutoff=cutoff,
                    expected_amount=amount,
                )

            except AffiliateAccountingError as exc:
                raise CommandError(
                    f"Settlement stopped for affiliate {affiliate_id}: "
                    f"{exc}. Earlier confirmed receipts are retained. "
                    "Run a fresh dry-run before retrying."
                ) from exc

            if payout is None:
                raise CommandError(
                    "Settlement stopped: expected receipt unavailable."
                )

            confirmed_receipts += 1

            self.stdout.write(
                f"RECEIPT CONFIRMED affiliate={affiliate_id} "
                f"payout={payout.pk} amount={payout.amount_credits} CR"
            )

        self.stdout.write(
            f"SETTLEMENT COMPLETE: {confirmed_receipts} receipts confirmed"
        )
