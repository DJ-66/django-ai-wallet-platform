"""Owner-bound checkout transport for Bitcoin Forever.

Never authorizes settlement or Bitcoin publication.
An ambiguous provider attempt must not automatically be repeated.
"""

from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .btc_forever_contract import PRICE_USD
from .btc_forever_services import (
    BTCForeverError,
    assert_payment_intent,
)
from .btc_forever_sui_verification import (
    address,
    quote_snapshot,
    quote_time,
)
from .models import BTCForeverOrder, PaymentIntent
from .payment_policy import seller_is_platform
from .vending_services import (
    VendingProductError,
    prepare_vending_checkout,
)


ATTEMPT_KEY = "btc_forever_checkout_attempt_v1"


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def require_enabled():
    for flag in (
        "BTC_FOREVER_ENABLED",
        "BTC_FOREVER_CHECKOUT_ENABLED",
        "BTC_FOREVER_PUBLICATION_ENABLED",
        "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
    ):
        require(
            getattr(settings, flag, False),
            "Provider checkout unavailable",
        )


def https_origin(value, *, configuration=False):
    require(
        isinstance(value, str)
        and bool(value)
        and "\\" not in value
        and not any(ord(ch) <= 32 or ord(ch) == 127 for ch in value),
        "Invalid checkout destination",
    )

    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise BTCForeverError(
            "Invalid checkout destination"
        ) from exc

    require(
        parsed.scheme.lower() == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None,
        "HTTPS checkout destination required",
    )

    if configuration:
        require(
            parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment,
            "Checkout origin configuration is invalid",
        )

    return (
        parsed.hostname.lower(),
        port or 443,
    )


def destination(method):
    if method in {"btc", "doge"}:
        configured = getattr(
            settings,
            "BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN",
            "",
        )

        host, port = https_origin(
            configured,
            configuration=True,
        )

        return f"{host}:{port}"

    if method == "sui":
        return address(
            getattr(
                settings,
                "BTC_FOREVER_SUI_RECIPIENT_ADDRESS",
                "",
            )
        )

    raise BTCForeverError("Unsupported payment method")


def locked_checkout_order(buyer, order_id):
    require(
        getattr(buyer, "is_authenticated", False)
        and getattr(buyer, "is_active", False),
        "Authentication required",
    )

    try:
        scope = BTCForeverOrder.objects.filter(
            pk=order_id,
            buyer_id=buyer.pk,
            buyer__is_active=True,
        )

        intent_id = scope.values_list(
            "payment_intent_id", flat=True
        ).first()

        require(
            intent_id is not None,
            "Checkout order unavailable",
        )

        # Follow the established payment-verification lock order.
        intent = PaymentIntent.objects.select_for_update().get(
            pk=intent_id
        )

        order = scope.select_for_update().get(
            payment_intent_id=intent.pk
        )

    except (
        BTCForeverOrder.DoesNotExist,
        PaymentIntent.DoesNotExist,
        ValidationError,
        ValueError,
        TypeError,
    ) as exc:
        raise BTCForeverError(
            "Checkout order unavailable"
        ) from exc

    assert_payment_intent(order, intent)

    require(
        order.customer_authorized_at is not None
        and order.customer_authorized_binding_sha256
            == order.binding_sha256,
        "Customer authorization required",
    )

    require(
        order.status == "awaiting_payment"
        and order.paid_at is None
        and intent.status in {"created", "invoice_created"}
        and intent.paid_at is None
        and intent.fulfilled_at is None
        and not intent.settlement_reference,
        "Checkout payment state unavailable",
    )

    product = intent.vending_product

    require(
        product is not None
        and product.is_active
        and product.price_usd == PRICE_USD
        and seller_is_platform(product.seller),
        "Platform settlement unavailable",
    )

    return order, intent


def attempt_identity(order, intent, target):
    return {
        "version": 1,
        "order_id": str(order.pk),
        "intent_id": str(intent.pk),
        "payment_method": order.payment_method,
        "payment_binding_sha256":
            order.payment_binding_sha256,
        "destination": target,
    }


def checkout_result(order, intent, target):
    result = {
        "order_id": str(order.pk),
        "intent_id": str(intent.pk),
        "payment_method": order.payment_method,
    }

    if order.payment_method in {"btc", "doge"}:
        require(
            intent.status == "invoice_created"
            and bool(intent.btcpay_invoice_id)
            and bool(intent.btcpay_checkout_link),
            "Checkout preparation requires reconciliation",
        )

        host, port = https_origin(
            intent.btcpay_checkout_link
        )

        require(
            f"{host}:{port}" == target,
            "Unapproved BTCPay checkout destination",
        )

        result["checkout_url"] = intent.btcpay_checkout_link
        return result

    require(
        order.payment_method == "sui"
        and intent.status == "created",
        "Invalid SUI checkout state",
    )

    snapshot = quote_snapshot(order, intent)

    require(
        snapshot["recipient"] == target,
        "Unapproved SUI settlement recipient",
    )

    now = timezone.now()

    require(
        quote_time(snapshot["quoted_at"]) <= now
        and now < quote_time(snapshot["expires_at"]),
        "SUI quote expired or unavailable",
    )

    result["quote"] = snapshot

    return result


def prepare_provider_checkout(*, buyer, order_id):
    """Prepare or recover one provider checkout attempt."""

    require_enabled()

    # Commit the attempt before making an external request.
    # A durable atomic block refuses unsafe nesting inside an
    # ordinary surrounding production transaction.
    with transaction.atomic(durable=True):
        order, intent = locked_checkout_order(
            buyer, order_id
        )

        target = destination(order.payment_method)
        identity = attempt_identity(order, intent, target)

        metadata = dict(intent.metadata or {})
        previous = metadata.get(ATTEMPT_KEY)

        if previous is not None:
            require(
                isinstance(previous, dict)
                and all(
                    previous.get(key) == value
                    for key, value in identity.items()
                )
                and previous.get("state") in {
                    "started", "completed"
                },
                "Checkout attempt binding mismatch",
            )

            # A stored valid response may be recovered.
            # A started attempt without a valid response fails
            # closed; never create another provider obligation.
            # Persist completion after recovering valid evidence.
            result = checkout_result(
                order, intent, target
            )

            if previous["state"] != "completed":
                previous["state"] = "completed"
                metadata[ATTEMPT_KEY] = previous
                intent.metadata = metadata
                intent.save(update_fields=[
                    "metadata", "updated_at"
                ])

            return result

        require(
            intent.status == "created"
            and not intent.btcpay_invoice_id
            and not intent.btcpay_checkout_link
            and not any(
                key.startswith("sui_")
                for key in metadata
            ),
            "Unexpected existing provider checkout",
        )

        metadata[ATTEMPT_KEY] = {
            **identity,
            "state": "started",
            "started_at": timezone.now().isoformat(),
        }

        intent.metadata = metadata
        intent.save(update_fields=[
            "metadata", "updated_at"
        ])

    require_enabled()

    # The existing FANZ provider engines are reused unchanged.
    try:
        prepare_vending_checkout(payment_intent=intent)
    except VendingProductError as exc:
        # The committed attempt remains. An interrupted external
        # response must be reconciled before another attempt.
        raise BTCForeverError(
            "Checkout preparation requires reconciliation"
        ) from exc

    with transaction.atomic(durable=True):
        order, intent = locked_checkout_order(
            buyer, order_id
        )

        metadata = dict(intent.metadata or {})
        previous = metadata.get(ATTEMPT_KEY)

        require(
            isinstance(previous, dict)
            and all(
                previous.get(key) == value
                for key, value in identity.items()
            ),
            "Checkout attempt binding mismatch",
        )

        result = checkout_result(
            order, intent, target
        )

        previous["state"] = "completed"
        metadata[ATTEMPT_KEY] = previous

        intent.metadata = metadata
        intent.save(update_fields=[
            "metadata", "updated_at"
        ])

        return result


def read_provider_checkout(*, buyer, order_id):
    """Read a completed, owner-bound checkout without provider calls."""

    require_enabled()

    with transaction.atomic():
        order, intent = locked_checkout_order(
            buyer, order_id
        )

        target = destination(order.payment_method)
        identity = attempt_identity(order, intent, target)

        previous = (intent.metadata or {}).get(ATTEMPT_KEY)

        require(
            isinstance(previous, dict)
            and previous.get("state") == "completed"
            and all(
                previous.get(key) == value
                for key, value in identity.items()
            ),
            "Completed checkout unavailable",
        )

        return checkout_result(
            order, intent, target
        )
