"""Universal direct-referral accounting.

No payment integrations or automatic settlement are enabled here.
Only verified, newly completed events may call the accrual service.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import (
    AffiliateCommission,
    AffiliateWeeklyPayout,
    BidWallet,
    WalletTransaction,
)
from .models import AffiliatePayoutAllocation, AffiliateCommissionReversal
from .utils import SYSTEM_WALLET_USERNAME


PARAGUAY = ZoneInfo("America/Asuncion")
ZERO = Decimal("0.00")
MAX_WALLET_CREDITS = 2147483647


class AffiliateAccountingError(Exception):
    pass


def commission_amount(source_kind, source_credits):
    if (
        type(source_credits) is not int
        or not 0 < source_credits <= MAX_WALLET_CREDITS
    ):
        raise ValueError("Invalid commission basis.")

    if source_kind in ("credit_purchase", "founder_sale"):
        return Decimal(source_credits) * Decimal("0.10")

    if source_kind == "autopost_publication":
        if source_credits not in (3, 5):
            raise ValueError("Invalid AutoPoster charge.")
        return Decimal("1.00")

    raise ValueError("Ineligible commission source.")


def _record_verified_event(
    *,
    source_kind,
    source_id,
    customer_id,
    source_credits,
    node_commission_awarded,
):
    """Internal interface for future canonical payment adapters.

    The caller must verify settlement, source identity, eligibility
    and any existing Node compensation in its payment transaction.
    """

    if not getattr(
        settings, "FANZ_AFFILIATE_ACCRUAL_ENABLED", False
    ):
        return None

    if not transaction.get_connection().in_atomic_block:
        raise AffiliateAccountingError(
            "Accrual requires an enclosing payment transaction."
        )

    if type(source_id) is not int or source_id <= 0:
        raise ValueError("Invalid source identity.")

    amount = commission_amount(source_kind, source_credits)

    identity = {
        "source_kind": source_kind,
        "source_id": source_id,
    }

    def verify_existing(existing):
        if (
            existing.customer_id_snapshot != customer_id
            or existing.source_credits != source_credits
            or existing.commission_credits != amount
            or node_commission_awarded
        ):
            raise AffiliateAccountingError(
                "Conflicting commission event."
            )
        return existing

    existing = AffiliateCommission.objects.filter(
        **identity
    ).first()

    if existing is not None:
        return verify_existing(existing)

    if node_commission_awarded:
        return None

    customer = BidWallet.objects.filter(
        user_id=customer_id,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).first()

    if customer is None:
        return None

    affiliate_id = customer.referred_by_id

    if not affiliate_id or affiliate_id == customer_id:
        return None

    if not BidWallet.objects.filter(
        user_id=affiliate_id,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).exists():
        return None

    earning, created = AffiliateCommission.objects.get_or_create(
        **identity,
        defaults={
            "customer_id": customer_id,
            "affiliate_id": affiliate_id,
            "customer_id_snapshot": customer_id,
            "affiliate_id_snapshot": affiliate_id,
            "source_credits": source_credits,
            "commission_credits": amount,
        },
    )

    return earning if created else verify_existing(earning)


def completed_week_cutoff(now=None):
    local = timezone.localtime(
        now or timezone.now(), PARAGUAY,
    )
    monday = local.date() - timedelta(days=local.weekday())

    return datetime.combine(
        monday, time.min, tzinfo=PARAGUAY,
    )


def _reconciled_affiliate_ledger(
    affiliate_id, *, lock=False, allow_deleted=False,
):
    """Fail closed on incomplete or conflicting allocation evidence."""

    from django.db.models import Q

    events_query = AffiliateCommission.objects.filter(
        affiliate_id_snapshot=affiliate_id,
    ).order_by("earned_at", "pk")

    if lock:
        if not transaction.get_connection().in_atomic_block:
            raise AffiliateAccountingError(
                "Ledger locking requires a transaction."
            )
        events_query = events_query.select_for_update()

    events = list(events_query)

    payouts = list(
        AffiliateWeeklyPayout.objects.filter(
            affiliate_id_snapshot=affiliate_id,
        ).order_by("week_end", "pk")
    )

    event_map = {event.pk: event for event in events}
    payout_map = {payout.pk: payout for payout in payouts}

    for row in [*events, *payouts]:
        if row.affiliate_id != affiliate_id:
            if not (allow_deleted and row.affiliate_id is None):
                raise AffiliateAccountingError(
                    "Affiliate ledger identity mismatch."
                )

    allocated = {event.pk: ZERO for event in events}
    payout_totals = {payout.pk: ZERO for payout in payouts}

    allocations = AffiliatePayoutAllocation.objects.filter(
        Q(payout__affiliate_id_snapshot=affiliate_id)
        | Q(commission__affiliate_id_snapshot=affiliate_id)
    )

    for allocation in allocations:
        event = event_map.get(allocation.commission_id)
        payout = payout_map.get(allocation.payout_id)

        if (
            event is None
            or payout is None
            or event.earned_at >= payout.week_end
            or allocation.amount_credits <= ZERO
        ):
            raise AffiliateAccountingError(
                "Invalid event allocation evidence."
            )

        allocated[event.pk] += allocation.amount_credits
        payout_totals[payout.pk] += allocation.amount_credits

    for payout in payouts:
        if payout_totals[payout.pk] != Decimal(
            payout.amount_credits
        ):
            raise AffiliateAccountingError(
                "Payout is missing exact allocation evidence."
            )

    reversals = {
        reversal.commission_id: reversal
        for reversal in AffiliateCommissionReversal.objects.filter(
            commission__affiliate_id_snapshot=affiliate_id,
        )
    }

    pending = {}

    for event in events:
        paid = allocated[event.pk]

        if paid < ZERO or paid > event.commission_credits:
            raise AffiliateAccountingError(
                "Commission event is over-allocated."
            )

        unpaid = event.commission_credits - paid
        reversal = reversals.get(event.pk)

        if reversal is not None:
            if (
                reversal.paid_credits != paid
                or reversal.cancelled_credits != unpaid
            ):
                raise AffiliateAccountingError(
                    "Reversal accounting does not reconcile."
                )

            pending[event.pk] = ZERO
        else:
            pending[event.pk] = unpaid

    return events, allocated, pending, payouts


def affiliate_ledger_totals(affiliate_id):
    """Read-only event-level balances."""

    _, _, pending, payouts = _reconciled_affiliate_ledger(
        affiliate_id,
    )

    return {
        "paid": sum(p.amount_credits for p in payouts),
        "pending": sum(pending.values(), ZERO),
    }



def validate_affiliate_cutoff(cutoff=None):
    """Return an eligible Monday midnight in America/Asuncion."""

    latest = completed_week_cutoff()
    cutoff = cutoff or latest

    if timezone.is_naive(cutoff):
        raise ValueError("Settlement cutoff must be timezone-aware.")

    cutoff = timezone.localtime(cutoff, PARAGUAY)

    if cutoff != completed_week_cutoff(cutoff) or cutoff > latest:
        raise ValueError("Invalid completed-week cutoff.")

    return cutoff


def preview_affiliate_week(affiliate_id, *, cutoff=None):
    """Read-only estimate. No wallet creation or credit transfer."""

    cutoff = validate_affiliate_cutoff(cutoff)

    recipient = BidWallet.objects.filter(
        user_id=affiliate_id,
        user__is_active=True,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).first()

    if recipient is None:
        return {
            "status": "ineligible",
            "amount_credits": 0,
            "carry_credits": ZERO,
        }

    events, _, pending, payouts = _reconciled_affiliate_ledger(
        affiliate_id,
    )

    outstanding = sum(
        (
            pending[event.pk]
            for event in events
            if event.earned_at < cutoff
        ),
        ZERO,
    )

    previous = next(
        (payout for payout in payouts if payout.week_end >= cutoff),
        None,
    )

    if previous is not None:
        if previous.week_end != cutoff:
            raise AffiliateAccountingError(
                "A later settlement already exists."
            )

        return {
            "status": "already_settled",
            "amount_credits": 0,
            "carry_credits": outstanding,
        }

    amount = int(outstanding)

    if recipient.credits + amount > MAX_WALLET_CREDITS:
        raise AffiliateAccountingError(
            "Wallet capacity exceeded."
        )

    return {
        "status": "ready" if amount else "no_whole_credits",
        "amount_credits": amount,
        "carry_credits": outstanding - Decimal(amount),
    }


@transaction.atomic
def settle_affiliate_week(
    affiliate_id, *, cutoff=None, expected_amount=None,
):
    """Pay whole CR and allocate each payment to eligible events."""

    if not getattr(
        settings, "FANZ_AFFILIATE_SETTLEMENT_ENABLED", False
    ):
        return None

    cutoff = validate_affiliate_cutoff(cutoff)

    if expected_amount is not None and (
        type(expected_amount) is not int
        or expected_amount < 0
    ):
        raise ValueError("Invalid expected settlement amount.")

    recipient_id = BidWallet.objects.filter(
        user_id=affiliate_id,
        user__is_active=True,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).values_list("pk", flat=True).first()

    if recipient_id is None:
        return None

    treasury_id = BidWallet.objects.filter(
        user__username=SYSTEM_WALLET_USERNAME,
    ).values_list("pk", flat=True).first()

    if treasury_id is None:
        raise AffiliateAccountingError(
            "Existing platform treasury wallet not found."
        )

    wallets = {
        wallet.pk: wallet
        for wallet in BidWallet.objects.select_for_update().filter(
            pk__in=[treasury_id, recipient_id],
        ).order_by("pk")
    }

    if len(wallets) != 2:
        raise AffiliateAccountingError("Wallet identity changed.")

    treasury = wallets[treasury_id]
    recipient = wallets[recipient_id]

    events, _, pending, payouts = _reconciled_affiliate_ledger(
        affiliate_id, lock=True,
    )

    previous = next(
        (payout for payout in payouts if payout.week_end >= cutoff),
        None,
    )

    if previous is not None:
        if previous.week_end == cutoff:
            return previous

        raise AffiliateAccountingError(
            "A later settlement already exists."
        )

    eligible = [
        event for event in events
        if event.earned_at < cutoff
        and pending[event.pk] > ZERO
    ]

    outstanding = sum(
        (pending[event.pk] for event in eligible),
        ZERO,
    )

    amount = int(outstanding)

    if expected_amount is not None and amount != expected_amount:
        raise AffiliateAccountingError(
            "Settlement preview changed; run a new dry-run."
        )

    if amount == 0:
        return None

    if treasury.credits < amount:
        raise AffiliateAccountingError(
            "Insufficient treasury credits; earnings preserved."
        )

    if recipient.credits + amount > MAX_WALLET_CREDITS:
        raise AffiliateAccountingError("Wallet capacity exceeded.")

    # Deterministic FIFO allocation: oldest event, then primary key.
    remaining = Decimal(amount)
    plan = []

    for event in eligible:
        portion = min(remaining, pending[event.pk])

        if portion > ZERO:
            plan.append((event.pk, portion))
            remaining -= portion

        if remaining == ZERO:
            break

    if remaining != ZERO:
        raise AffiliateAccountingError(
            "Payout allocation could not be completed."
        )

    treasury.credits -= amount
    recipient.credits += amount

    treasury.save(update_fields=["credits"])
    recipient.save(update_fields=["credits"])

    payment = WalletTransaction.objects.create(
        sender=treasury,
        receiver=recipient,
        amount=Decimal(amount),
        transaction_type="commission",
        reference=(
            f"Affiliate weekly payout:{affiliate_id}:"
            f"{cutoff.date().isoformat()}"
        ),
    )

    payout = AffiliateWeeklyPayout.objects.create(
        affiliate_id=affiliate_id,
        affiliate_id_snapshot=affiliate_id,
        week_end=cutoff,
        amount_credits=amount,
        payment_transaction=payment,
    )

    AffiliatePayoutAllocation.objects.bulk_create([
        AffiliatePayoutAllocation(
            payout=payout,
            commission_id=event_id,
            amount_credits=portion,
        )
        for event_id, portion in plan
    ])

    return payout


@transaction.atomic
def _record_verified_reversal(
    *,
    source_kind,
    source_id,
    verification_reference,
    reason,
    verified_by_id,
):
    """Internal, staff-verified exceptional event cancellation.

    No provider integration, refund endpoint, wallet debit or clawback.
    """

    from django.contrib.auth import get_user_model
    from django.db import IntegrityError

    if not getattr(
        settings, "FANZ_AFFILIATE_REVERSAL_ENABLED", False
    ):
        return None

    if type(source_id) is not int or source_id <= 0:
        raise ValueError("Invalid reversal source identity.")

    if (
        not isinstance(verification_reference, str)
        or not verification_reference.strip()
        or len(verification_reference.strip()) > 160
        or not isinstance(reason, str)
        or not reason.strip()
        or len(reason.strip()) > 255
    ):
        raise ValueError("Invalid reversal verification evidence.")

    verification_reference = verification_reference.strip()
    reason = reason.strip()

    if (
        type(verified_by_id) is not int
        or verified_by_id <= 0
        or not get_user_model().objects.filter(
            pk=verified_by_id,
            is_staff=True,
            is_active=True,
        ).exists()
    ):
        raise AffiliateAccountingError(
            "An active staff verifier is required."
        )

    event = AffiliateCommission.objects.filter(
        source_kind=source_kind,
        source_id=source_id,
    ).first()

    if event is None:
        raise AffiliateAccountingError(
            "No accrued commission for verified reversal."
        )

    affiliate_id = event.affiliate_id_snapshot

    # Match the settlement lock order: wallet before earning rows.
    # No treasury lock is needed because no transfer occurs.
    BidWallet.objects.select_for_update().filter(
        user_id=affiliate_id,
    ).first()

    events, allocated, pending, _ = _reconciled_affiliate_ledger(
        affiliate_id,
        lock=True,
        allow_deleted=True,
    )

    target = next(
        (row for row in events if row.pk == event.pk),
        None,
    )

    if target is None:
        raise AffiliateAccountingError(
            "Reversal event identity changed."
        )

    existing = AffiliateCommissionReversal.objects.filter(
        commission=target,
    ).first()

    if existing is not None:
        if (
            existing.verification_reference != verification_reference
            or existing.reason != reason
            or existing.verified_by_id_snapshot != verified_by_id
        ):
            raise AffiliateAccountingError(
                "Conflicting reversal evidence."
            )

        return existing

    try:
        with transaction.atomic():
            return AffiliateCommissionReversal.objects.create(
                commission=target,
                verification_reference=verification_reference,
                reason=reason,
                verified_by_id=verified_by_id,
                verified_by_id_snapshot=verified_by_id,
                paid_credits=allocated[target.pk],
                cancelled_credits=pending[target.pk],
            )
    except IntegrityError as exc:
        raise AffiliateAccountingError(
            "Conflicting reversal identity."
        ) from exc


def record_settled_credit_purchase(intent, result, *, external_id):
    """Accrue only newly delivered, settled credit purchases."""

    if not getattr(
        settings, "FANZ_AFFILIATE_ACCRUAL_ENABLED", False
    ):
        return None

    purchase, created = result

    if not created or intent.status != "settled":
        return None

    if (
        purchase.user_id != intent.user_id
        or purchase.package_id != intent.credit_package_id
        or purchase.external_id != external_id
    ):
        raise AffiliateAccountingError(
            "Credit purchase settlement identity mismatch."
        )

    if (
        intent.amount <= 0
        or purchase.amount_paid <= 0
        or intent.credit_package.credits <= 0
    ):
        return None

    # Existing Node compensation remains entirely independent.
    if purchase.source_type == "node" or purchase.source_node_id:
        return None

    return _record_verified_event(
        source_kind="credit_purchase",
        source_id=purchase.pk,
        customer_id=purchase.user_id,
        source_credits=int(intent.credit_package.credits),
        node_commission_awarded=False,
    )


def record_original_founder_sale(ledger):
    """Only canonical first-time platform Treasury sales qualify."""

    if not getattr(
        settings, "FANZ_AFFILIATE_ACCRUAL_ENABLED", False
    ):
        return None

    from .models import FounderOwnershipLedger

    if (
        ledger.transfer_type
        != FounderOwnershipLedger.TRANSFER_TREASURY_RELEASE
    ):
        return None

    if ledger.seller_root.username != SYSTEM_WALLET_USERNAME:
        return None

    if ledger.buyer_root_id == ledger.seller_root_id:
        return None

    # Do not compensate subsequent conveyances of previously
    # transferred Founder property, even if Treasury reacquires it.
    if FounderOwnershipLedger.objects.filter(
        founder_account_id=ledger.founder_account_id,
        sequence__lt=ledger.sequence,
    ).exists():
        return None

    return _record_verified_event(
        source_kind="founder_sale",
        source_id=ledger.pk,
        customer_id=ledger.buyer_root_id,
        source_credits=int(ledger.sale_price_credits),
        node_commission_awarded=False,
    )
