"""CUT-17 internal per-publication AutoPost billing."""

import os
import json
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from auctions.models import (
    AutoPostPublicationBillingReceipt,
    BidWallet,
    FounderAccount,
    ScheduledPublication,
    WalletTransaction,
)
from auctions.utils import SYSTEM_WALLET_USERNAME
from auctions.validators import validate_founder_handle


FOUNDER_FEE = 3
STANDARD_FEE = 5
PILOT_SIZE = 46

TRANSACTION_TYPE = "autopost_publication"

FEATURE_FLAG = "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED"
PILOT_FLAG = "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS"


class BillingConfigurationError(RuntimeError):
    pass


class InsufficientPublicationCredits(RuntimeError):
    pass


def billing_enabled():
    return os.environ.get(
        FEATURE_FLAG, "false"
    ).strip().lower() in ("1", "true", "yes", "on")


def approved_pilot_ids():
    raw = os.environ.get(PILOT_FLAG, "")

    try:
        values = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise BillingConfigurationError(
            "Invalid pilot identity configuration."
        ) from exc

    if (
        not isinstance(values, list)
        or len(values) != PILOT_SIZE
        or any(
            type(value) is not int or value <= 0
            for value in values
        )
        or len(set(values)) != PILOT_SIZE
    ):
        raise BillingConfigurationError(
            "Exactly 46 unique approved user IDs required."
        )

    return frozenset(values)


def is_billable_publication(publication):
    if not billing_enabled():
        return False

    if publication.media_asset_id is not None:
        return False

    if not publication.publication_key.startswith("ai:"):
        return False

    return publication.creator_id in approved_pilot_ids()


def publication_fee(account):
    founder = (
        FounderAccount.objects
        .select_for_update()
        .filter(current_account_id=account.pk)
        .first()
    )

    if founder is None:
        return STANDARD_FEE

    if founder.status not in (
        FounderAccount.STATUS_OWNED,
        FounderAccount.STATUS_LISTED,
    ):
        return STANDARD_FEE

    if founder.owner_root_id is None:
        return STANDARD_FEE

    try:
        handle = validate_founder_handle(founder.handle)
    except ValidationError:
        return STANDARD_FEE

    if handle.casefold() != account.username.casefold():
        return STANDARD_FEE

    return FOUNDER_FEE


def record_publication_fee(publication):
    """
    Record one fee inside the caller's publication transaction.

    The caller must finalize the publication and ownership
    attempt inside the same outer atomic transaction.
    """

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "Publication billing requires an atomic transaction."
        )

    locked = (
        ScheduledPublication.objects
        .select_for_update()
        .get(pk=publication.pk)
    )

    if not is_billable_publication(locked):
        return None

    if (
        locked.status != ScheduledPublication.STATUS_PUBLISHED
        or locked.feed_post_id is None
        or locked.published_at is None
    ):
        raise RuntimeError(
            "Billing requires a finalized publication."
        )

    existing = (
        AutoPostPublicationBillingReceipt.objects
        .filter(publication=locked)
        .first()
    )

    if existing is not None:
        return existing

    fee = publication_fee(locked.creator)

    try:
        customer = BidWallet.objects.get(
            user_id=locked.creator_id
        )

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
            BidWallet.objects
            .select_for_update()
            .get(pk=wallet_id)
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
        reference=f"autopost:publication:{locked.pk}",
    )

    return AutoPostPublicationBillingReceipt.objects.create(
        publication=locked,
        payment_transaction=payment,
    )
