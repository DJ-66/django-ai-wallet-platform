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


@transaction.atomic
def settle_affiliate_week(affiliate_id, *, cutoff=None):
    """Transfer whole earned credits through the existing wallet.

    Current-week earnings remain pending. Unpaid fractional credits
    carry forward. Wallet locks serialize concurrent settlements.
    """

    if not getattr(
        settings, "FANZ_AFFILIATE_SETTLEMENT_ENABLED", False
    ):
        return None

    latest = completed_week_cutoff()
    cutoff = cutoff or latest

    if timezone.is_naive(cutoff):
        raise ValueError("Settlement cutoff must be timezone-aware.")

    cutoff = timezone.localtime(cutoff, PARAGUAY)

    if cutoff != completed_week_cutoff(cutoff) or cutoff > latest:
        raise ValueError("Invalid completed-week cutoff.")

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

    previous = AffiliateWeeklyPayout.objects.filter(
        affiliate_id_snapshot=affiliate_id,
        week_end__gte=cutoff,
    ).order_by("week_end").first()

    if previous:
        if previous.week_end == cutoff:
            return previous
        raise AffiliateAccountingError(
            "A later settlement already exists."
        )

    earned = AffiliateCommission.objects.filter(
        affiliate_id=affiliate_id,
        affiliate_id_snapshot=affiliate_id,
        earned_at__lt=cutoff,
    ).aggregate(total=Sum("commission_credits"))["total"] or ZERO

    paid = AffiliateWeeklyPayout.objects.filter(
        affiliate_id_snapshot=affiliate_id,
    ).aggregate(total=Sum("amount_credits"))["total"] or 0

    outstanding = earned - Decimal(paid)

    if outstanding < 0:
        raise AffiliateAccountingError(
            "Commission ledger reconciliation failed."
        )

    amount = int(outstanding)

    if amount == 0:
        return None

    if treasury.credits < amount:
        raise AffiliateAccountingError(
            "Insufficient treasury credits; earnings preserved."
        )

    if recipient.credits + amount > MAX_WALLET_CREDITS:
        raise AffiliateAccountingError("Wallet capacity exceeded.")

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

    return AffiliateWeeklyPayout.objects.create(
        affiliate_id=affiliate_id,
        affiliate_id_snapshot=affiliate_id,
        week_end=cutoff,
        amount_credits=amount,
        payment_transaction=payment,
    )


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
