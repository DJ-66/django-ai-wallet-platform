"""Atomic per-publication payments for public AutoPost."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from auctions.ai_services.autopost_publication_billing import (
    BillingConfigurationError,
    InsufficientPublicationCredits,
    TRANSACTION_TYPE,
    publication_fee,
)
from auctions.models import (
    AutoPostConfiguration,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    BidWallet,
    WalletTransaction,
)
from auctions.utils import SYSTEM_WALLET_USERNAME


def validate_public_authorization(config, *, at=None):
    now = at if at is not None else timezone.now()

    from auctions.ai_services.autopost_public_policy import (
        legacy_creator_accounts,
    )

    if config.account.username.casefold() in legacy_creator_accounts():
        raise ValidationError(
            "Account is enrolled in legacy AutoPost."
        )

    if (
        config.billing_mode != config.BILLING_PAY_PER_POST
        or not config.enabled
        or not config.account.is_active
        or config.interval_hours != 24
        or config.pay_per_post_authorized_at is None
        or config.pay_per_post_authorized_at > now
    ):
        raise ValidationError(
            "Active pay-per-publication authorization required."
        )


def record_public_publication_fee(publication_id):
    """Must execute within the enclosing publication transaction."""

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "Public AutoPost billing requires an atomic transaction."
        )

    config_id = AutoPostPublication.objects.values_list(
        "configuration_id", flat=True
    ).get(pk=publication_id)

    config = (
        AutoPostConfiguration.objects
        .select_for_update()
        .select_related("account")
        .get(pk=config_id)
    )

    publication = (
        AutoPostPublication.objects
        .select_for_update()
        .get(pk=publication_id, configuration_id=config_id)
    )

    if publication.billing_mode != config.BILLING_PAY_PER_POST:
        raise ValidationError("Publication billing mode mismatch.")

    if (
        publication.status != AutoPostPublication.STATUS_PUBLISHED
        or publication.feed_post_id is None
        or publication.published_at is None
        or publication.feed_post.user_id != config.account_id
    ):
        raise RuntimeError(
            "Billing requires a finalized account-owned publication."
        )

    existing = AutoPostPublicationBillingReceipt.objects.filter(
        public_publication=publication
    ).first()

    if existing is not None:
        return existing

    validate_public_authorization(config)

    fee = publication_fee(config.account)

    try:
        customer = BidWallet.objects.get(user_id=config.account_id)
        platform = BidWallet.objects.get(
            user__username=SYSTEM_WALLET_USERNAME
        )
    except BidWallet.DoesNotExist as exc:
        raise BillingConfigurationError(
            "Required publication billing wallet missing."
        ) from exc

    if customer.pk == platform.pk:
        raise BillingConfigurationError(
            "Platform wallet cannot pay itself."
        )

    wallets = {}

    for wallet_id in sorted((customer.pk, platform.pk)):
        wallets[wallet_id] = (
            BidWallet.objects.select_for_update().get(pk=wallet_id)
        )

    customer = wallets[customer.pk]
    platform = wallets[platform.pk]

    if customer.credits < fee:
        raise InsufficientPublicationCredits(
            "Insufficient credits for AutoPost publication."
        )

    customer.credits -= fee
    platform.credits += fee

    customer.save(update_fields=["credits"])
    platform.save(update_fields=["credits"])

    payment = WalletTransaction.objects.create(
        sender=customer,
        receiver=platform,
        amount=fee,
        transaction_type=TRANSACTION_TYPE,
        reference=f"autopost:public:{publication.pk}",
    )

    receipt = AutoPostPublicationBillingReceipt.objects.create(
        public_publication=publication,
        payment_transaction=payment,
    )

    from auctions.affiliate_commissions import (
        _record_verified_event,
    )

    _record_verified_event(
        source_kind="autopost_publication",
        source_id=receipt.pk,
        customer_id=config.account_id,
        source_credits=fee,
        node_commission_awarded=False,
    )

    return receipt
