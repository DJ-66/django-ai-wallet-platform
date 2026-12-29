"""BTC Forever SUI payment proof.

Freezes an attempt and verifies wallet ownership and checkpoint
evidence. Does not settle the payment or authorize publication.
"""

import hashlib
import json
import re

from datetime import datetime, timedelta, timezone as utc
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .btc_forever_services import (
    BTCForeverError,
    assert_payment_intent,
)
from .models import BTCForeverOrder, PaymentIntent
from .sui_adapter import (
    SuiAdapterError,
    verify_personal_message,
    verify_sui_payment,
)
from .sui_quote_services import (
    SuiPaymentQuoteError,
    _parse_quote_datetime,
)


ATTEMPT = "btc_forever_sui_attempt"


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def enabled():
    return (
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        and getattr(
            settings,
            "BTC_FOREVER_SUI_VERIFICATION_ENABLED",
            False,
        )
    )


def address(value):
    value = str(value or "").strip().lower()

    require(
        bool(re.fullmatch(r"0x[0-9a-f]{64}", value))
        and value != "0x" + "0" * 64,
        "Invalid SUI wallet address",
    )

    return value


def mist(value):
    value = str(value)

    require(
        bool(re.fullmatch(r"[0-9]{1,20}", value)),
        "Invalid SUI payment amount",
    )

    result = int(value)

    require(
        0 < result <= 2**64 - 1,
        "Invalid SUI payment amount",
    )

    return result


def quote_time(value):
    try:
        return _parse_quote_datetime(value)
    except SuiPaymentQuoteError as exc:
        raise BTCForeverError(
            "Invalid frozen SUI quote timestamp"
        ) from exc


def quote_snapshot(order, intent):
    assert_payment_intent(order, intent)

    require(
        order.payment_method == "sui",
        "SUI payment intent required",
    )

    metadata = intent.metadata or {}

    require(
        metadata.get("sui_network") == "mainnet",
        "Invalid quote network",
    )

    recipient = address(
        metadata.get("sui_recipient_address")
    )

    required = mist(
        metadata.get("sui_required_mist")
    )

    quoted = quote_time(
        metadata.get("sui_quoted_at")
    )

    expires = quote_time(
        metadata.get("sui_quote_expires_at")
    )

    require(
        quoted < expires,
        "Invalid quote interval",
    )

    return {
        "order_id": str(order.pk),
        "intent_id": str(intent.pk),
        "binding_sha256": order.binding_sha256,
        "payment_binding_sha256":
            order.payment_binding_sha256,
        "recipient": recipient,
        "amount_mist": str(required),
        "quoted_at": quoted.isoformat(),
        "expires_at": expires.isoformat(),
        "network": "mainnet",
    }


def pending_order(order, intent):
    require(
        order.status == "awaiting_payment"
        and intent.status in {
            "created", "invoice_created", "processing",
        }
        and intent.paid_at is None
        and not intent.settlement_reference,
        "Invalid SUI payment state",
    )


@transaction.atomic
def begin_sui_attempt(
    *,
    buyer,
    order_id,
    payer_address,
    expected_recipient,
    expected_amount,
):
    require(
        enabled()
        and getattr(
            settings,
            "BTC_FOREVER_CHECKOUT_ENABLED",
            False,
        )
        and getattr(
            settings,
            "BTC_FOREVER_PUBLICATION_ENABLED",
            False,
        ),
        "SUI checkout disabled",
    )

    require(
        buyer.is_authenticated and buyer.is_active,
        "Authenticated buyer required",
    )

    payer = address(payer_address)

    intent_id = BTCForeverOrder.objects.filter(
        pk=order_id,
        buyer_id=buyer.pk,
    ).values_list(
        "payment_intent_id", flat=True
    ).first()

    require(intent_id is not None, "Order not found")

    intent = PaymentIntent.objects.select_for_update().get(
        pk=intent_id
    )

    order = BTCForeverOrder.objects.select_for_update().get(
        pk=order_id,
        buyer_id=buyer.pk,
        payment_intent_id=intent.pk,
    )

    pending_order(order, intent)

    snapshot = quote_snapshot(order, intent)
    now = timezone.now()

    require(
        quote_time(snapshot["quoted_at"])
        <= now
        < quote_time(snapshot["expires_at"]),
        "SUI quote expired or unavailable",
    )

    require(
        snapshot["recipient"] == address(expected_recipient)
        and snapshot["amount_mist"]
            == str(mist(expected_amount))
        and payer != snapshot["recipient"],
        "SUI quote or paying wallet mismatch",
    )

    metadata = dict(intent.metadata or {})

    previous = metadata.get(ATTEMPT)

    if previous is not None:
        require(
            isinstance(previous, dict)
            and all(
                previous.get(k) == v
                for k, v in snapshot.items()
            )
            and previous.get("payer_address") == payer,
            "Existing payment attempt cannot be changed",
        )

        return previous

    attempt = {
        **snapshot,
        "payer_address": payer,
        "started_at": now.isoformat(),
    }

    metadata[ATTEMPT] = attempt
    intent.metadata = metadata

    intent.save(
        update_fields=["metadata", "updated_at"]
    )

    return attempt


def proof_message(order, intent, digest, payer):
    snapshot = quote_snapshot(order, intent)
    attempt = (intent.metadata or {}).get(ATTEMPT)

    require(
        isinstance(attempt, dict)
        and all(
            attempt.get(k) == v
            for k, v in snapshot.items()
        )
        and attempt.get("payer_address") == payer,
        "Frozen SUI attempt mismatch",
    )

    started = quote_time(attempt.get("started_at"))

    require(
        quote_time(snapshot["quoted_at"])
        <= started
        < quote_time(snapshot["expires_at"]),
        "Invalid SUI attempt time",
    )

    payload = {
        **attempt,
        "tx_digest": digest,
    }

    return (
        "FANZ BTC Forever SUI payment proof v1\n"
        + json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        )
    )


def verify_sui_order(
    *,
    buyer,
    order_id,
    tx_digest,
    payer_address,
    signature,
):
    """Return verified evidence only. No settlement writes."""

    require(enabled(), "SUI verification disabled")

    require(
        buyer.is_authenticated and buyer.is_active,
        "Authenticated buyer required",
    )

    digest = str(tx_digest or "").strip()
    payer = address(payer_address)

    require(
        bool(re.fullmatch(
            r"[1-9A-HJ-NP-Za-km-z]{32,44}",
            digest,
        )),
        "Invalid SUI transaction digest",
    )

    require(
        isinstance(signature, str)
        and 1 <= len(signature) <= 16384,
        "Wallet signature required",
    )

    order = (
        BTCForeverOrder.objects
        .select_related(
            "payment_intent",
            "payment_intent__vending_product",
        )
        .filter(
            pk=order_id,
            buyer_id=buyer.pk,
        )
        .first()
    )

    require(
        order is not None
        and order.payment_intent_id is not None,
        "Order not found",
    )

    intent = order.payment_intent
    pending_order(order, intent)

    message = proof_message(
        order, intent, digest, payer
    )

    attempt = intent.metadata[ATTEMPT]

    require(
        not PaymentIntent.objects.filter(
            settlement_source="sui",
            settlement_reference=digest,
        ).exclude(pk=intent.pk).exists(),
        "SUI digest already claimed",
    )

    try:
        signed = verify_personal_message(
            message=message,
            signature=signature,
            expected_address=payer,
        )

        require(
            isinstance(signed, dict)
            and signed.get("valid") is True
            and signed.get("signer_address") == payer,
            "Wallet signature invalid",
        )

        response = verify_sui_payment(
            tx_digest=digest,
            recipient_address=attempt["recipient"],
            minimum_amount_mist=int(
                attempt["amount_mist"]
            ),
            require_checkpoint=True,
        )

    except SuiAdapterError as exc:
        raise BTCForeverError(
            "SUI verification unavailable"
        ) from exc

    return _checkpoint_proof(
        attempt=attempt,
        digest=digest,
        payer=payer,
        message=message,
        response=response,
    )


def _checkpoint_proof(*, attempt, digest, payer, message, response):
    """Validate checkpoint evidence for an independently verified payer."""

    require(
        isinstance(response, dict),
        "Invalid SUI verifier response",
    )

    verified = response.get("verification")

    require(
        isinstance(verified, dict)
        and verified.get("network") == "mainnet"
        and verified.get("tx_digest") == digest
        and verified.get("sender_address") == payer
        and verified.get("recipient_address")
            == attempt["recipient"]
        and verified.get("coin_type")
            == "0x2::sui::SUI"
        and verified.get("success") is True
        and verified.get("sufficient") is True,
        "SUI payment verification mismatch",
    )

    received = mist(verified.get("received_mist"))

    require(
        mist(verified.get("minimum_amount_mist"))
            == int(attempt["amount_mist"])
        and received >= int(attempt["amount_mist"]),
        "SUI payment amount mismatch",
    )

    stamp = str(
        verified.get("checkpoint_timestamp_ms", "")
    )

    require(
        bool(re.fullmatch(r"[0-9]{1,16}", stamp)),
        "Confirmed checkpoint required",
    )

    try:
        confirmed = datetime(
            1970, 1, 1, tzinfo=utc.utc
        ) + timedelta(milliseconds=int(stamp))

    except (ValueError, OverflowError) as exc:
        raise BTCForeverError(
            "Invalid checkpoint timestamp"
        ) from exc

    require(
        quote_time(attempt["quoted_at"])
        <= quote_time(attempt["started_at"])
        <= confirmed
        < quote_time(attempt["expires_at"]),
        "Payment outside frozen quote window",
    )

    return {
        **attempt,
        "tx_digest": digest,
        "received_mist": str(received),
        "checkpoint_timestamp_ms": stamp,
        "message_sha256": hashlib.sha256(
            message.encode("utf-8")
        ).hexdigest(),
        "wallet_verified": True,
        "checkpoint_verified": True,
        "publication_authorized": False,
    }
