from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import (
    FounderCartItem,
    PaymentIntent,
)
from .sui_adapter import (
    SuiAdapterError,
    quote_sui_payment,
)


class SuiPaymentQuoteError(RuntimeError):
    pass


def _parse_quote_datetime(value):
    value = str(value or "").strip()

    if not value:
        raise SuiPaymentQuoteError(
            "SUI quote has no expiration time."
        )

    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise SuiPaymentQuoteError(
            "SUI quote has invalid expiration time."
        ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=dt_timezone.utc
        )

    return parsed


def _validate_sui_intent(intent):
    if (
        intent.settlement_source
        != PaymentIntent.SETTLEMENT_SUI
    ):
        raise SuiPaymentQuoteError(
            "PaymentIntent is not configured "
            "for SUI settlement."
        )

    method = str(
        (intent.metadata or {}).get(
            "payment_method",
            "",
        )
    ).strip().lower()

    if method != "sui":
        raise SuiPaymentQuoteError(
            "PaymentIntent is not configured "
            "for the SUI payment method."
        )



def founder_vending_reservation_is_active(item, *, now=None):
    now = now or timezone.now()

    return bool(
        item.status == FounderCartItem.STATUS_QUOTED
        and item.reservation_expires_at is not None
        and item.reservation_expires_at > now
    )


def founder_vending_sui_checkout_state(*, item, intent):
    """
    Pure eligibility decision for an existing vending obligation.

    Never contact the provider or modify the payment or reservation.
    The durable relation, not a browser-supplied identifier, binds them.
    """
    if (
        item.payment_intent_id != intent.pk
        or item.cart.purchaser_id != intent.user_id
        or item.payment_method != FounderCartItem.PAYMENT_SUI
        or intent.purpose != "founder_purchase"
        or intent.settlement_source != PaymentIntent.SETTLEMENT_SUI
    ):
        return "blocked", {}

    from .founder_services import is_protected_founder_purchase_intent

    now = timezone.now()

    if (
        not founder_vending_reservation_is_active(item, now=now)
        or intent.status != "created"
        or intent.paid_at is not None
        or intent.fulfilled_at is not None
        or intent.settlement_reference
    ):
        return "recover", {}

    metadata = intent.metadata or {}

    if not isinstance(metadata, dict):
        return "recover", {}

    if is_protected_founder_purchase_intent(intent):
        return "recover", {}

    try:
        _validate_sui_intent(intent)
    except SuiPaymentQuoteError:
        return "recover", {}

    snapshot_item = metadata.get("founder_cart_item_id")

    if (
        snapshot_item is not None
        and str(snapshot_item) != str(item.pk)
    ):
        return "recover", {}

    if metadata.get("purchase_channel") == "p2p":
        return "recover", {}

    frozen_fields = (
        "sui_network",
        "sui_recipient_address",
        "sui_required_mist",
        "sui_amount",
        "sui_usd_price",
        "sui_quoted_at",
        "sui_quote_expires_at",
    )

    # The initial quote may be retried only when no frozen quote
    # fields have ever been recorded. Partial quotes fail closed.
    if not any(field in metadata for field in frozen_fields):
        return "prepare", {}

    try:
        if metadata.get("sui_network", "mainnet") != "mainnet":
            return "recover", {}

        recipient = str(
            metadata.get("sui_recipient_address") or ""
        ).strip()

        required_mist = int(
            str(metadata.get("sui_required_mist") or "0")
        )

        expires_at = _parse_quote_datetime(
            metadata.get("sui_quote_expires_at")
        )

        if (
            not recipient
            or required_mist <= 0
            or required_mist > 2**64 - 1
            or expires_at <= now
        ):
            return "recover", {}

        amount = Decimal(required_mist) / Decimal("1000000000")

        reported_amount = metadata.get("sui_amount")

        if reported_amount not in (None, ""):
            reported = Decimal(str(reported_amount))

            if not reported.is_finite() or reported != amount:
                return "recover", {}

    except (
        TypeError,
        ValueError,
        InvalidOperation,
        SuiPaymentQuoteError,
    ):
        return "recover", {}

    return "pay", {
        "amount_sui": format(amount, "f"),
        "required_mist": str(required_mist),
        "recipient_address": recipient,
        "sui_usd_price": metadata.get("sui_usd_price", ""),
        "quote_expires_at": metadata["sui_quote_expires_at"],
    }


@transaction.atomic
def freeze_founder_vending_sui_quote(
    *, purchaser, cart_item_id, payment_intent_id,
):
    """
    Vending-specific quote entry point.

    Lock and recheck the original obligation before any preparation.
    An existing valid or historical quote never triggers repricing.
    """
    try:
        intent = (
            PaymentIntent.objects
            .select_for_update()
            .get(pk=payment_intent_id)
        )

        item = (
            FounderCartItem.objects
            .select_for_update(of=("self",))
            .select_related("cart")
            .get(pk=cart_item_id, cart__purchaser=purchaser)
        )
    except (
        PaymentIntent.DoesNotExist,
        FounderCartItem.DoesNotExist,
    ) as exc:
        raise SuiPaymentQuoteError(
            "SUI vending checkout was not found."
        ) from exc

    state, _ = founder_vending_sui_checkout_state(
        item=item, intent=intent,
    )

    if state == "blocked":
        raise SuiPaymentQuoteError(
            "SUI checkout does not match reservation."
        )

    if state != "prepare":
        return intent, False

    return _freeze_locked_sui_quote(intent)


def _freeze_locked_sui_quote(intent):
    _validate_sui_intent(intent)
    from .founder_services import is_protected_founder_purchase_intent

    if is_protected_founder_purchase_intent(intent):
        raise SuiPaymentQuoteError(
            "Protected Founder payment requires operator reconciliation."
        )

    metadata = dict(
        intent.metadata or {}
    )

    # Never silently reprice a quote while a buyer may
    # already be paying it.
    if (
        metadata.get("sui_required_mist")
        and metadata.get(
            "sui_recipient_address"
        )
        and metadata.get(
            "sui_quote_expires_at"
        )
    ):
        return intent, False

    try:
        amount_usd = Decimal(
            str(intent.amount)
        )
    except InvalidOperation as exc:
        raise SuiPaymentQuoteError(
            "PaymentIntent has invalid USD amount."
        ) from exc

    if amount_usd <= 0:
        raise SuiPaymentQuoteError(
            "PaymentIntent amount must be positive."
        )

    try:
        response = quote_sui_payment(
            amount_usd=amount_usd,
        )
    except SuiAdapterError as exc:
        raise SuiPaymentQuoteError(
            "Unable to obtain SUI payment quote."
        ) from exc

    quote = response.get("quote")

    if not isinstance(quote, dict):
        raise SuiPaymentQuoteError(
            "Sui service returned no payment quote."
        )

    if quote.get("network") != "mainnet":
        raise SuiPaymentQuoteError(
            "SUI quote is not for mainnet."
        )

    recipient = str(
        quote.get(
            "recipient_address",
            "",
        )
    ).strip().lower()

    if not recipient:
        raise SuiPaymentQuoteError(
            "SUI quote has no recipient address."
        )

    try:
        required_mist = int(
            quote.get(
                "amount_mist",
                "0",
            )
        )
    except (TypeError, ValueError) as exc:
        raise SuiPaymentQuoteError(
            "SUI quote has invalid MIST amount."
        ) from exc

    if required_mist <= 0:
        raise SuiPaymentQuoteError(
            "SUI quote amount must be positive."
        )

    quote_expires_at = str(
        quote.get(
            "quote_expires_at",
            "",
        )
    ).strip()

    _parse_quote_datetime(
        quote_expires_at
    )

    metadata.update({
        "sui_network":
            "mainnet",
        "sui_recipient_address":
            recipient,
        "sui_required_mist":
            str(required_mist),
        "sui_amount":
            str(
                quote.get(
                    "amount_sui",
                    "",
                )
            ),
        "sui_usd_price":
            str(
                quote.get(
                    "sui_usd_price",
                    "",
                )
            ),
        "sui_quoted_at":
            str(
                quote.get(
                    "quoted_at",
                    "",
                )
            ),
        "sui_quote_expires_at":
            quote_expires_at,
    })

    intent.metadata = metadata

    intent.save(
        update_fields=[
            "metadata",
            "updated_at",
        ]
    )

    return intent, True


@transaction.atomic
def freeze_sui_quote(
    *,
    payment_intent_id,
):
    """
    Freeze the authoritative mainnet SUI quote for a
    generic FANZ PaymentIntent.

    The browser never chooses the recipient or amount.
    """
    intent = (
        PaymentIntent.objects
        .select_for_update()
        .get(pk=payment_intent_id)
    )

    return _freeze_locked_sui_quote(
        intent
    )


@transaction.atomic
def freeze_founder_sui_quote(
    *,
    payment_intent_id,
):
    """
    Founder compatibility wrapper around the generic
    FANZ SUI quote primitive.
    """
    intent = (
        PaymentIntent.objects
        .select_for_update()
        .get(pk=payment_intent_id)
    )

    if intent.purpose != "founder_purchase":
        raise SuiPaymentQuoteError(
            "PaymentIntent is not a Founder purchase."
        )

    try:
        item = FounderCartItem.objects.get(
            payment_intent=intent
        )
    except FounderCartItem.DoesNotExist as exc:
        raise SuiPaymentQuoteError(
            "SUI Founder payment has no cart item."
        ) from exc

    if (
        item.payment_method
        != FounderCartItem.PAYMENT_SUI
    ):
        raise SuiPaymentQuoteError(
            "Founder reservation is not "
            "a SUI purchase."
        )

    return _freeze_locked_sui_quote(
        intent
    )
