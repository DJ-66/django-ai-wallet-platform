"""Bounded refresh of existing visible Bitcoin Forever receipts.

No scheduler, live client construction, signing, funding, submission,
initial public release or automatic reactivation of private receipts.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .btc_forever_mainnet_release import (
    _automatic_refresh_enabled,
    _enabled as release_enabled,
    refresh_mainnet_public_release,
)
from .btc_forever_publication_prepare import require
from .btc_forever_wall import public_receipt_policy
from .models import BTCForeverPublication


DEFAULT_BATCH_LIMIT = 20
MAX_BATCH_LIMIT = 100


def refresh_due_public_receipts(
    *,
    rpc,
    reverify_payment,
    expected_wallet,
    limit=DEFAULT_BATCH_LIMIT,
    refresh_after_seconds=None,
):
    """Refresh a deterministic, bounded selection of visible receipts.

    Each publication has its own durable verification transaction.
    A failed receipt does not prevent processing the remaining batch.

    Expected verification failures are reported by exception type
    without exposing provider responses, credentials or signed bytes.

    A skipped receipt was changed or revoked since selection.
    No skipped receipt is automatically made public.
    """

    _automatic_refresh_enabled()
    release_enabled()

    require(
        not transaction.get_connection().in_atomic_block,
        "Automatic refresh requires an outermost batch",
    )

    policy = public_receipt_policy()

    require(
        policy is not None,
        "Invalid public receipt policy",
    )

    min_confirmations, max_age_seconds = policy

    require(
        type(limit) is int
        and 1 <= limit <= MAX_BATCH_LIMIT,
        "Invalid automatic refresh batch limit",
    )

    if refresh_after_seconds is None:
        refresh_after_seconds = max(
            1,
            max_age_seconds // 2,
        )

    require(
        type(refresh_after_seconds) is int
        and 1 <= refresh_after_seconds <= max_age_seconds,
        "Invalid automatic refresh interval",
    )

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected publisher wallet",
    )

    require(
        callable(rpc) and callable(reverify_payment),
        "Trusted independent verification required",
    )

    now = timezone.now()
    due_before = now - timedelta(
        seconds=refresh_after_seconds
    )

    # Never select a private publication. Null or future receipt
    # timestamps are not trusted and require fresh verification.
    targets = list(
        BTCForeverPublication.objects.filter(
            network="main",
            visible=True,
            status="confirmed",
            order__status="confirmed",
        ).filter(
            Q(verified_at__isnull=True)
            | Q(verified_at__lte=due_before)
            | Q(verified_at__gt=now)
        ).order_by(
            F("verified_at").asc(nulls_first=True),
            "pk",
        ).values_list(
            "pk",
            "order_id",
            "verified_at",
            "updated_at",
        )[:limit]
    )

    results = []

    for publication_id, order_id, verified_at, updated_at in targets:
        result = {
            "publication_id": publication_id,
        }

        try:
            refreshed = refresh_mainnet_public_release(
                order_id=order_id,
                rpc=rpc,
                reverify_payment=reverify_payment,
                expected_wallet=expected_wallet,
                min_confirmations=min_confirmations,
                _automatic_target=(
                    publication_id,
                    verified_at,
                    updated_at,
                ),
            )

        except Exception as exc:
            result["result"] = "failed"
            result["error"] = type(exc).__name__

        else:
            if refreshed is None:
                result["result"] = "skipped"
            elif refreshed is True:
                result["result"] = "refreshed"
            else:
                result["result"] = "revoked"

        results.append(result)

    return results
