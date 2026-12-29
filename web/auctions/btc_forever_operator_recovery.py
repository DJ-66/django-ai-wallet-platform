"""Private, database-only Bitcoin Forever recovery diagnostics.

Stored evidence is not live blockchain evidence.

This module never authorizes submission, resubmission, funding,
signing, reservation release, payment changes or public visibility.
No RPC client, payment reader, HTTP endpoint or scheduler is provided.
"""

import hashlib
import re

from datetime import timedelta
from decimal import InvalidOperation

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone

from .btc_forever_authorization import assert_authorized
from .btc_forever_contract import message_digest
from .btc_forever_publication_prepare import require
from .btc_forever_services import BTCForeverError
from .btc_forever_wall import public_receipt_policy

from .models import BTCForeverPublication


DEFAULT_LIMIT = 20
MAX_LIMIT = 100

VALID_STATES = {
    "prepared",
    "submitted",
    "confirmed",
    "reorg",
}

HASH_PATTERN = re.compile(r"[0-9a-f]{64}")

INVALID_EVIDENCE = (
    BTCForeverError,
    ObjectDoesNotExist,
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    OverflowError,
    InvalidOperation,
)


def _identifier(value):
    return (
        isinstance(value, str)
        and HASH_PATTERN.fullmatch(value) is not None
    )


def _signed_digest(value):
    if not isinstance(value, str):
        return None

    try:
        raw = bytes.fromhex(value)
    except ValueError:
        return None

    if not raw or raw.hex() != value.lower():
        return None

    return hashlib.sha256(raw).hexdigest()


def _receipt_state(row, now, policy, issues):
    if row.status != "confirmed":
        if row.visible:
            issues.append("nonconfirmed_visibility_flag")

        return "not_confirmed"

    if not (
        _identifier(row.block_hash)
        and type(row.block_height) is int
        and row.block_height >= 1
        and type(row.block_transaction_count) is int
        and row.block_transaction_count > 0
        and type(row.block_tx_index) is int
        and 0 <= row.block_tx_index < row.block_transaction_count
        and row.confirmations > 0
    ):
        issues.append("invalid_receipt_coordinates")

    if row.verified_at is None:
        issues.append("missing_confirmation_timestamp")
        return "missing_timestamp"

    if row.verified_at > now:
        issues.append("future_confirmation_timestamp")
        return "future_timestamp"

    if policy is None:
        return "invalid_public_policy"

    minimum, maximum_age = policy

    if row.verified_at < now - timedelta(seconds=maximum_age):
        return "stale"

    if row.confirmations < minimum:
        return "insufficient_confirmations"

    return "fresh_stored"


def _describe(row, now, policy):
    order = row.order
    issues = []

    if not (
        row.network == "main"
        and row.status in VALID_STATES
        and row.status == order.status
        and _identifier(row.txid)
        and _identifier(row.binding_sha256)
        and row.binding_sha256 == order.binding_sha256
        and type(row.fee_sats) is int
        and row.fee_sats > 0
        and row.op_return_vout in {0, 1}
    ):
        issues.append("publication_journal_binding_mismatch")

    try:
        if row.message_sha256 != message_digest(order.message):
            issues.append("publication_message_binding_mismatch")
    except INVALID_EVIDENCE:
        issues.append("publication_message_binding_mismatch")

    signed_digest = _signed_digest(row.signed_hex)

    if signed_digest is None:
        issues.append("invalid_signed_transaction_encoding")

    try:
        assert_authorized(order)
    except INVALID_EVIDENCE:
        issues.append("durable_payment_authorization_invalid")

    reservations = list(row.inputs.all())

    if not reservations:
        issues.append("missing_input_reservations")

    elif any(
        item.network != "main"
        or not _identifier(item.previous_txid)
        or type(item.previous_vout) is not int
        or not 0 <= item.previous_vout <= 0xffffffff
        for item in reservations
    ):
        issues.append("invalid_input_reservation_structure")

    # Structural checks cannot establish that the reserved
    # outpoints are the actual decoded transaction inputs.
    # Exact input binding remains unverified in this service.

    attempt = getattr(row, "submission_attempt", None)

    if attempt is None:
        attempt_state = "none"

        if row.status == "prepared":
            classification = "prepared_without_attempt"
        else:
            classification = "stored_observation_without_attempt"

    else:
        if attempt.state in {"claimed", "accepted"}:
            attempt_state = attempt.state
        else:
            attempt_state = "invalid"

        if not (
            attempt.publication_id == row.pk
            and attempt.txid == row.txid
            and attempt.binding_sha256 == row.binding_sha256
            and signed_digest is not None
            and attempt.signed_sha256 == signed_digest
        ):
            issues.append("submission_attempt_binding_mismatch")

        if not (
            attempt.claimed_at is not None
            and (
                (
                    attempt.state == "claimed"
                    and attempt.accepted_at is None
                )
                or (
                    attempt.state == "accepted"
                    and attempt.accepted_at is not None
                    and attempt.accepted_at >= attempt.claimed_at
                )
            )
        ):
            issues.append("invalid_submission_attempt_state")

        if attempt.state == "claimed":
            if row.status == "prepared":
                classification = "unresolved_submission_claim"
            else:
                classification = "unacknowledged_stored_observation"

        elif attempt.state == "accepted":
            classification = "acknowledged_submission"

            if row.status == "prepared":
                issues.append("accepted_attempt_with_prepared_journal")

        else:
            classification = "invalid_submission_attempt"

    stored_chain_state = {
        "prepared": "no_stored_observation",
        "submitted": "stored_submission_observation",
        "confirmed": "stored_confirmation",
        "reorg": "stored_reorganization",
    }.get(row.status, "invalid_stored_state")

    receipt_state = _receipt_state(
        row,
        now,
        policy,
        issues,
    )

    manual_review_required = bool(
        issues
        or attempt_state == "claimed"
        or row.status == "reorg"
        or receipt_state in {
            "stale",
            "missing_timestamp",
            "future_timestamp",
            "insufficient_confirmations",
            "invalid_public_policy",
        }
    )

    # Explicit output allowlist. No signed bytes, customer messages,
    # authorization proof, outpoints, credentials or buyer identity.
    return {
        "publication_id": row.pk,
        "journal_status": (
            row.status
            if row.status in VALID_STATES
            else "invalid"
        ),
        "attempt_state": attempt_state,
        "classification": classification,
        "stored_chain_state": stored_chain_state,
        "receipt_state": receipt_state,
        "visibility_flag": row.visible,
        "reservation_count": len(reservations),
        "integrity_issues": sorted(set(issues)),
        "manual_review_required": manual_review_required,
        "live_chain_verified": False,
        "exact_input_binding_verified": False,
        "transaction_absence_established": False,
        "submission_authorized": False,
        "reservation_release_authorized": False,
    }


def inspect_mainnet_publications(
    *,
    limit=DEFAULT_LIMIT,
    after_id=0,
):
    """Return a bounded diagnostic page from a read-only DB snapshot.

    The caller must provide a private trusted operator boundary.
    This internal service is not an HTTP endpoint or an authorization
    decision for any Bitcoin Forever operation.
    """

    require(
        getattr(
            settings,
            "BTC_FOREVER_OPERATOR_RECOVERY_ENABLED",
            False,
        ) is True,
        "Operator recovery diagnostics disabled",
    )

    require(
        type(limit) is int and 1 <= limit <= MAX_LIMIT,
        "Invalid operator diagnostics limit",
    )

    require(
        type(after_id) is int and after_id >= 0,
        "Invalid operator diagnostics cursor",
    )

    connection = transaction.get_connection()

    require(
        connection.vendor == "postgresql",
        "PostgreSQL read-only snapshot required",
    )

    require(
        not connection.in_atomic_block,
        "Operator diagnostics require an outermost transaction",
    )

    with transaction.atomic(durable=True):
        # PostgreSQL enforces the read-only boundary independently
        # of the Python implementation. The repeatable-read snapshot
        # keeps journal, payment claims and reservations consistent.
        with connection.cursor() as cursor:
            cursor.execute(
                "SET TRANSACTION ISOLATION LEVEL "
                "REPEATABLE READ, READ ONLY"
            )

        now = timezone.now()
        policy = public_receipt_policy()

        rows = list(
            BTCForeverPublication.objects.filter(
                network="main",
                pk__gt=after_id,
            ).select_related(
                "order",
                "order__payment_intent",
                "submission_attempt",
            ).prefetch_related(
                "inputs",
            ).order_by("pk")[:limit + 1]
        )

        more = len(rows) > limit
        selected = rows[:limit]

        items = [
            _describe(row, now, policy)
            for row in selected
        ]

        return {
            "items": items,
            "next_after_id": (
                selected[-1].pk if more else None
            ),
        }
