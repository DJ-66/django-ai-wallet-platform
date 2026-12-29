import hashlib
from datetime import datetime, timedelta, timezone as utc

from django.db import connection, transaction
from django.utils import timezone

from .models import (
    FounderCartItem,
    PaymentIntent,
)
from .sui_adapter import (
    SuiAdapterError,
    verify_sui_payment,
)
from .sui_quote_services import (
    SuiPaymentQuoteError,
    _parse_quote_datetime,
)


class SuiPaymentSettlementError(RuntimeError):
    pass


def _validate_sui_intent(intent):
    if (
        intent.settlement_source
        != PaymentIntent.SETTLEMENT_SUI
    ):
        raise SuiPaymentSettlementError(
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
        raise SuiPaymentSettlementError(
            "PaymentIntent is not configured "
            "for the SUI payment method."
        )


def _lock_unique_sui_digest(intent, digest):
    if connection.vendor != "postgresql":
        raise SuiPaymentSettlementError(
            "SUI settlement requires PostgreSQL replay protection."
        )

    if not connection.in_atomic_block:
        raise SuiPaymentSettlementError(
            "SUI settlement requires an atomic transaction."
        )

    lock_key = int.from_bytes(
        hashlib.sha256(
            ("fanz:sui:payment:" + digest).encode("utf-8")
        ).digest()[:8],
        byteorder="big",
        signed=True,
    )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s)",
            [lock_key],
        )

    if PaymentIntent.objects.filter(
        settlement_source=PaymentIntent.SETTLEMENT_SUI,
        settlement_reference=digest,
    ).exclude(pk=intent.pk).exists():
        raise SuiPaymentSettlementError(
            "SUI transaction has already been assigned to another payment."
        )


def _settle_locked_sui_payment(
    intent,
    *,
    tx_digest,
    recipient_address,
    minimum_amount_mist,
    bakery_proof=None,
):
    _validate_sui_intent(intent)

    # Until the dedicated BTC Forever signed-payment verifier
    # is qualified, do not accept this service through generic
    # SUI settlement entry points.
    if (
        (intent.metadata or {}).get("service")
            == "btc_forever_publication"
        or (
            intent.vending_product_id
            and intent.vending_product.fulfillment_type
                == "btc_forever_publication"
        )
    ):
        raise SuiPaymentSettlementError(
            "Dedicated BTC Forever SUI verification is required."
        )

    # Standalone rebrands currently support BTC/DOGE only.
    # Enforce this independently of the HTTP checkout endpoint.
    rebrand_metadata = intent.metadata or {}
    is_rebrand = (
        rebrand_metadata.get("service") == "founder_coin_rebrand"
        or (
            intent.vending_product_id
            and intent.vending_product.fulfillment_type == "coin_rebrand"
        )
    )
    if is_rebrand:
        from .models import EconomyAsset

        try:
            asset_id = int(rebrand_metadata["asset_id"])
            if not 0 < asset_id <= 2**63 - 1:
                raise ValueError()
            founder_id = EconomyAsset.objects.values_list(
                "founder_account_id", flat=True
            ).get(pk=asset_id)
        except (
            KeyError, TypeError, ValueError, OverflowError,
            EconomyAsset.DoesNotExist,
        ) as exc:
            raise SuiPaymentSettlementError(
                "Coin Rebrand payment asset is invalid."
            ) from exc

        if founder_id is None:
            raise SuiPaymentSettlementError(
                "Standalone coin rebrands require BTC or DOGE."
            )

    # Bakery payments require their own verified wallet proof.
    # Never accept them through an older settlement endpoint.
    is_bakery = (
        (intent.metadata or {}).get("service") == "coin_bakery_creation"
        or (
            intent.vending_product_id
            and intent.vending_product.fulfillment_type
                == "coin_bakery_creation"
        )
    )

    if bool(is_bakery) != (bakery_proof is not None):
        raise SuiPaymentSettlementError(
            "Dedicated Coin Bakery SUI verification is required."
        )

    digest = str(tx_digest or "").strip()
    recipient = str(
        recipient_address or ""
    ).strip().lower()

    try:
        minimum_mist = int(
            minimum_amount_mist
        )
    except (TypeError, ValueError) as exc:
        raise SuiPaymentSettlementError(
            "SUI payment amount is invalid."
        ) from exc

    if not digest:
        raise SuiPaymentSettlementError(
            "SUI transaction digest is required."
        )

    if not recipient:
        raise SuiPaymentSettlementError(
            "SUI payment recipient is required."
        )

    if minimum_mist <= 0:
        raise SuiPaymentSettlementError(
            "SUI payment amount must be positive."
        )

    # Idempotent retry of the same accepted transaction.
    if intent.status in {
        "settled",
        "fulfilled",
    }:
        if intent.settlement_reference != digest:
            raise SuiPaymentSettlementError(
                "PaymentIntent is already settled "
                "with another SUI transaction."
            )

        if bakery_proof is not None:
            previous = (intent.metadata or {}).get(
                "bakery_sui_payment_proof", {}
            )
            if not isinstance(previous, dict) or any(
                previous.get(key) != value
                for key, value in bakery_proof.items()
            ):
                raise SuiPaymentSettlementError(
                    "Bakery payment proof mismatch."
                )

        return intent, False

    metadata = intent.metadata or {}

    frozen_recipient = str(
        metadata.get(
            "sui_recipient_address",
            "",
        )
    ).strip().lower()

    try:
        frozen_minimum_mist = int(
            metadata.get(
                "sui_required_mist",
                "0",
            )
        )
    except (TypeError, ValueError) as exc:
        raise SuiPaymentSettlementError(
            "SUI payment quote is invalid."
        ) from exc

    if recipient != frozen_recipient:
        raise SuiPaymentSettlementError(
            "SUI payment recipient does not match "
            "the frozen quote."
        )

    if minimum_mist != frozen_minimum_mist:
        raise SuiPaymentSettlementError(
            "SUI payment amount does not match "
            "the frozen quote."
        )

    try:
        expires_at = _parse_quote_datetime(
            metadata.get(
                "sui_quote_expires_at"
            )
        )
    except SuiPaymentQuoteError as exc:
        raise SuiPaymentSettlementError(
            str(exc)
        ) from exc

    if timezone.now() >= expires_at and bakery_proof is None:
        raise SuiPaymentSettlementError(
            "SUI payment quote has expired. "
            "Please request a new quote."
        )

    if intent.status not in {
        "created",
        "invoice_created",
        "processing",
    }:
        raise SuiPaymentSettlementError(
            "PaymentIntent cannot accept SUI settlement "
            f"from status {intent.status}."
        )

    _lock_unique_sui_digest(intent, digest)

    try:
        response = verify_sui_payment(
            tx_digest=digest,
            recipient_address=recipient,
            minimum_amount_mist=minimum_mist,
            **({"require_checkpoint": True}
               if bakery_proof is not None else {}),
        )
    except SuiAdapterError as exc:
        raise SuiPaymentSettlementError(
            "Unable to verify SUI payment."
        ) from exc

    verification = response.get(
        "verification"
    )

    if not isinstance(verification, dict):
        raise SuiPaymentSettlementError(
            "Sui verifier returned no verification."
        )

    if verification.get("network") != "mainnet":
        raise SuiPaymentSettlementError(
            "SUI payment was not verified on mainnet."
        )

    if verification.get("tx_digest") != digest:
        raise SuiPaymentSettlementError(
            "SUI transaction digest mismatch."
        )

    if (
        str(
            verification.get(
                "recipient_address",
                "",
            )
        ).strip().lower()
        != recipient
    ):
        raise SuiPaymentSettlementError(
            "SUI payment recipient mismatch."
        )

    if verification.get("success") is not True:
        raise SuiPaymentSettlementError(
            "SUI transaction was not successful."
        )

    if verification.get("sufficient") is not True:
        raise SuiPaymentSettlementError(
            "SUI payment amount is insufficient."
        )

    try:
        received_mist = int(
            verification.get(
                "received_mist",
                "0",
            )
        )
    except (TypeError, ValueError) as exc:
        raise SuiPaymentSettlementError(
            "SUI verifier returned invalid amount."
        ) from exc

    if received_mist < minimum_mist:
        raise SuiPaymentSettlementError(
            "SUI payment amount is below minimum."
        )

    if bakery_proof is not None:
        if verification.get("sender_address") != bakery_proof["payer_address"]:
            raise SuiPaymentSettlementError(
                "SUI transaction sender does not match signing wallet."
            )

        if verification.get("coin_type") != "0x2::sui::SUI":
            raise SuiPaymentSettlementError("Invalid payment coin type.")

        try:
            timestamp_ms = int(verification["checkpoint_timestamp_ms"])
            confirmed = (
                datetime(1970, 1, 1, tzinfo=utc.utc)
                + timedelta(milliseconds=timestamp_ms)
            )
            quoted = _parse_quote_datetime(metadata["sui_quoted_at"])
            started = _parse_quote_datetime(bakery_proof["attempt_started_at"])
        except (KeyError, TypeError, ValueError, OverflowError,
                SuiPaymentQuoteError) as exc:
            raise SuiPaymentSettlementError(
                "Confirmed payment timestamp unavailable."
            ) from exc

        if not quoted <= started <= confirmed < expires_at:
            raise SuiPaymentSettlementError(
                "SUI payment was outside the frozen quote window."
            )

        metadata = dict(metadata)
        metadata["bakery_sui_payment_proof"] = {
            **bakery_proof,
            "checkpoint_timestamp_ms": str(timestamp_ms),
        }
        intent.metadata = metadata

    intent.settlement_reference = digest
    intent.status = "settled"

    if intent.paid_at is None:
        intent.paid_at = timezone.now()

    intent.save(
        update_fields=[
            "settlement_reference",
            "status",
            "paid_at",
            "updated_at",
        ] + (["metadata"] if bakery_proof is not None else [])
    )

    return intent, True


@transaction.atomic
def settle_sui_payment(
    *,
    payment_intent_id,
    tx_digest,
    recipient_address,
    minimum_amount_mist,
):
    intent = (
        PaymentIntent.objects
        .select_for_update()
        .get(pk=payment_intent_id)
    )

    return _settle_locked_sui_payment(
        intent,
        tx_digest=tx_digest,
        recipient_address=recipient_address,
        minimum_amount_mist=minimum_amount_mist,
    )


@transaction.atomic
def settle_founder_sui_payment(
    *,
    payment_intent_id,
    tx_digest,
    recipient_address,
    minimum_amount_mist,
):
    intent = (
        PaymentIntent.objects
        .select_for_update()
        .get(pk=payment_intent_id)
    )

    if intent.purpose != "founder_purchase":
        raise SuiPaymentSettlementError(
            "PaymentIntent is not a Founder purchase."
        )

    try:
        item = FounderCartItem.objects.get(
            payment_intent=intent
        )
    except FounderCartItem.DoesNotExist as exc:
        raise SuiPaymentSettlementError(
            "SUI Founder payment has no cart item."
        ) from exc

    if (
        item.payment_method
        != FounderCartItem.PAYMENT_SUI
    ):
        raise SuiPaymentSettlementError(
            "Founder reservation is not "
            "a SUI purchase."
        )

    return _settle_locked_sui_payment(
        intent,
        tx_digest=tx_digest,
        recipient_address=recipient_address,
        minimum_amount_mist=minimum_amount_mist,
    )
