"""Internal, one-attempt mainnet submission service.

The irreversible claim commits before any submission RPC.
An uncertain outcome never authorizes another automatic send.

No network client, signing, funding, replacement, automatic
worker, commercial activation or public entry point.
"""

import hashlib

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .btc_forever_mainnet_journal import (
    _lock_mainnet_publisher,
)

from .btc_forever_mainnet_observation import (
    _enabled as observation_enabled,
    _ObservationRPC,
    _check_journal,
    _check_signed_transaction,
    _observe,
    _apply_observation,
    reconcile_mainnet_publication,
)

from .btc_forever_mainnet_publisher import (
    _snapshot,
    validate_mainnet_prepared_transaction,
)

from .btc_forever_publication_journal import (
    lock_order,
    check_payment,
)

from .btc_forever_publication_prepare import require

from .models import (
    BTCForeverPublication,
    BTCForeverSubmissionAttempt,
)


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED",
            False,
        ) is True,
        "Mainnet controlled submission disabled",
    )

    observation_enabled()


def _signed_digest(row):
    return hashlib.sha256(
        bytes.fromhex(row.signed_hex)
    ).hexdigest()


def _locked_publication(order):
    row = (
        BTCForeverPublication.objects.select_for_update()
        .filter(order=order)
        .first()
    )

    require(
        row is not None,
        "Existing durable publication required",
    )

    _check_journal(order, row)

    return row


def _check_attempt(row, attempt):
    require(
        attempt.publication_id == row.pk
        and attempt.txid == row.txid
        and attempt.binding_sha256 == row.binding_sha256
        and attempt.signed_sha256 == _signed_digest(row)
        and attempt.state in {"claimed", "accepted"},
        "Durable submission attempt binding mismatch",
    )


def _eligibility(
    rpc,
    order,
    row,
    *,
    expected_wallet,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
):
    """Inspect first, then validate an unknown prepared transaction."""

    require(
        row.status == "prepared",
        "Prepared publication required",
    )

    readonly = _ObservationRPC(rpc)

    initial_tip = _snapshot(
        readonly,
        expected_wallet,
    )

    _check_signed_transaction(readonly, order, row)

    observed = _observe(readonly, order, row)

    require(
        _snapshot(readonly, expected_wallet) == initial_tip,
        "Chain tip changed during submission observation",
    )

    if observed["status"] != "unknown":
        return {
            "observed_status": _apply_observation(
                order, row, observed
            ),
        }

    proof = validate_mainnet_prepared_transaction(
        rpc,
        signed_hex=row.signed_hex,
        message=order.message,
        expected_wallet=expected_wallet,
        max_fee_sats=max_fee_sats,
        max_fee_rate_sat_vb=max_fee_rate_sat_vb,
        min_input_confirmations=min_input_confirmations,
    )

    expected_inputs = sorted(
        ("main", item["txid"], item["vout"])
        for item in proof["inputs"]
    )

    actual_inputs = sorted(
        row.inputs.values_list(
            "network",
            "previous_txid",
            "previous_vout",
        )
    )

    require(
        proof["network"] == "main"
        and proof["txid"] == row.txid
        and proof["signed_hex"] == row.signed_hex
        and proof["message_sha256"] == row.message_sha256
        and proof["op_return_vout"] == row.op_return_vout
        and proof["fee_sats"] == row.fee_sats
        and expected_inputs == actual_inputs
        and proof["validated_tip"] == initial_tip,
        "Fresh submission proof does not match durable journal",
    )

    return {"validated_tip": initial_tip}


def submit_mainnet_publication(
    *,
    order_id,
    rpc,
    reverify_payment,
    expected_wallet,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
):
    """Claim once and submit only the already reserved signed bytes.

    All later invocations are read-only reconciliations, regardless
    of whether the original attempt obtained an acknowledgment.

    A crash even before sending may conservatively strand a claim.
    This service intentionally provides no automatic reset or retry.
    """

    _enabled()

    require(callable(rpc), "Trusted submission RPC required")

    require(
        callable(reverify_payment),
        "Independent payment reverification required",
    )

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected publisher wallet",
    )

    require(
        all(
            type(value) is int and value > 0
            for value in (
                max_fee_sats,
                max_fee_rate_sat_vb,
                min_input_confirmations,
            )
        ),
        "Invalid submission fee or confirmation policy",
    )

    policy = {
        "expected_wallet": expected_wallet,
        "max_fee_sats": max_fee_sats,
        "max_fee_rate_sat_vb": max_fee_rate_sat_vb,
        "min_input_confirmations": min_input_confirmations,
    }

    claim_id = None

    # Phase 1: commit the unique irreversible attempt.
    with transaction.atomic(durable=True):
        _enabled()
        _lock_mainnet_publisher()

        order, intent = lock_order(order_id)
        row = _locked_publication(order)

        existing = (
            BTCForeverSubmissionAttempt.objects
            .select_for_update()
            .filter(publication=row)
            .first()
        )

        if existing is not None:
            _check_attempt(row, existing)

        elif row.status == "prepared":
            check_payment(order, intent, reverify_payment)

            result = _eligibility(
                rpc, order, row, **policy
            )

            if "observed_status" in result:
                return result["observed_status"]

            attempt = BTCForeverSubmissionAttempt.objects.create(
                publication=row,
                txid=row.txid,
                binding_sha256=row.binding_sha256,
                signed_sha256=_signed_digest(row),
                state="claimed",
            )

            claim_id = attempt.pk

    # An existing attempt or a non-prepared publication never
    # obtains permission to send again.
    if claim_id is None:
        return reconcile_mainnet_publication(
            order_id=order_id,
            rpc=rpc,
            expected_wallet=expected_wallet,
        )

    # Phase 2: only this invocation, which created the claim,
    # can reach the single submission call below.
    #
    # A rollback or interruption here leaves Phase 1 committed.
    with transaction.atomic(durable=True):
        _enabled()
        _lock_mainnet_publisher()

        order, intent = lock_order(order_id)
        row = _locked_publication(order)

        attempt = (
            BTCForeverSubmissionAttempt.objects
            .select_for_update()
            .get(pk=claim_id)
        )

        _check_attempt(row, attempt)

        require(
            attempt.state == "claimed",
            "Submission claim is no longer available",
        )

        if row.status != "prepared":
            return row.status

        check_payment(order, intent, reverify_payment)

        result = _eligibility(
            rpc, order, row, **policy
        )

        if "observed_status" in result:
            return result["observed_status"]

        require(
            _snapshot(
                _ObservationRPC(rpc),
                expected_wallet,
            ) == result["validated_tip"],
            "Chain tip changed before submission",
        )

        # No other mutating RPC method exists in this service.
        # The transaction is not constructed, funded or signed here.
        acknowledged = rpc("sendrawtransaction", row.signed_hex)

        require(
            acknowledged == row.txid,
            "Unexpected submission acknowledgment",
        )

        attempt.state = "accepted"
        attempt.accepted_at = timezone.now()

        attempt.save(update_fields=[
            "state",
            "accepted_at",
        ])

        return _apply_observation(
            order,
            row,
            {"status": "submitted"},
        )
