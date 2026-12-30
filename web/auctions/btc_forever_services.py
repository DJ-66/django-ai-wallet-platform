"""Durable reviewed BTC Forever orders.

No invoice transport, signing or blockchain broadcast in this module.
Accepted generic settlement is not sufficient publication authorization.
"""

import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .btc_forever_contract import (
    PRICE_USD,
    PAYMENT_RAILS,
    payment_binding,
    PRODUCT_KEY,
    SERVICE_KEY,
    message_bytes,
    order_binding,
)
from .models import BTCForeverOrder, PaymentIntent, VendingProduct
from .vending_services import (
    VendingProductError,
    create_vending_payment_intent,
)


class BTCForeverError(RuntimeError):
    pass


def assert_binding(order):
    try:
        expected = order_binding(
            order.pk, order.buyer_id, order.message
        )
    except ValueError as exc:
        raise BTCForeverError("Invalid bound message") from exc

    if (
        order.binding_sha256 != expected
        or order.price_usd != PRICE_USD
        or not order.consented_at
    ):
        raise BTCForeverError("Order binding mismatch")

    return expected


def assert_approved(order):
    expected = assert_binding(order)

    customer_at = getattr(order, "customer_authorized_at", None)
    customer_binding = getattr(
        order, "customer_authorized_binding_sha256", ""
    )

    if customer_at is not None or customer_binding:
        # Customer authorization is a distinct, durable path.
        # Never manufacture an operator or operator approval.
        if (
            customer_at is None
            or customer_binding != expected
            or not order.consented_at
            or customer_at < order.consented_at
            or order.reviewer_id
            or order.reviewed_at
            or order.approved_binding_sha256
            or order.status not in {
                "approved", "awaiting_payment", "payment_review",
                "paid", "prepared", "submitted", "confirmed", "reorg",
            }
        ):
            raise BTCForeverError(
                "Exact customer authorization required"
            )
        return

    # Preserve the historical operator approval contract.
    if (
        not order.reviewer_id
        or not order.reviewed_at
        or order.approved_binding_sha256 != expected
    ):
        raise BTCForeverError("Exact content approval required")


@transaction.atomic
def create_review_order(*, buyer, request_id, message, consent):
    if not getattr(settings, "BTC_FOREVER_ENABLED", False):
        raise BTCForeverError("BTC Forever unavailable")

    if not buyer.is_authenticated or consent is not True:
        raise BTCForeverError("Authentication and consent required")

    try:
        key = uuid.UUID(str(request_id))
        message_bytes(message)
    except (ValueError, TypeError, AttributeError) as exc:
        raise BTCForeverError("Invalid message submission") from exc

    # Serialize creation for each account.
    buyer = get_user_model().objects.select_for_update().get(
        pk=buyer.pk,
        is_active=True,
    )

    digest = order_binding(key, buyer.pk, message)

    previous = BTCForeverOrder.objects.filter(pk=key).first()

    if previous is not None:
        if (
            previous.buyer_id != buyer.pk
            or previous.binding_sha256 != digest
        ):
            raise BTCForeverError("Request identity conflict")

        assert_binding(previous)
        return previous

    recent = BTCForeverOrder.objects.filter(
        buyer=buyer,
        created_at__gte=timezone.now() - timedelta(hours=1),
    ).count()

    if recent >= 5:
        raise BTCForeverError("Review request limit reached")

    return BTCForeverOrder.objects.create(
        id=key,
        buyer=buyer,
        message=message,
        binding_sha256=digest,
        price_usd=PRICE_USD,
        consented_at=timezone.now(),
        status="review",
    )


@transaction.atomic
def review_order(*, order_id, reviewer, expected_binding, approve):
    # Human operator only. No automatically approved content.
    if not reviewer.is_authenticated:
        raise BTCForeverError("Operator required")

    reviewer = get_user_model().objects.get(
        pk=reviewer.pk,
        is_active=True,
        is_superuser=True,
    )

    order = BTCForeverOrder.objects.select_for_update().get(
        pk=order_id
    )

    if order.buyer_id == reviewer.pk:
        raise BTCForeverError("Self-approval prohibited")

    if order.status != "review":
        raise BTCForeverError("Order is not awaiting review")

    if assert_binding(order) != expected_binding:
        raise BTCForeverError("Review binding mismatch")

    if type(approve) is not bool:
        raise BTCForeverError("Explicit review decision required")

    order.status = "approved" if approve else "rejected"
    order.reviewer = reviewer
    order.reviewed_at = timezone.now()
    order.approved_binding_sha256 = (
        expected_binding if approve else ""
    )

    order.save(update_fields=[
        "status",
        "reviewer",
        "reviewed_at",
        "approved_binding_sha256",
        "updated_at",
    ])

    return order


def assert_payment_intent(order, intent):
    assert_approved(order)

    metadata = intent.metadata or {}
    product = intent.vending_product

    method = order.payment_method

    if method not in PAYMENT_RAILS:
        raise BTCForeverError("Unsupported bound payment method")

    expected_source, _ = PAYMENT_RAILS[method]

    expected_payment_binding = payment_binding(
        order.pk, order.buyer_id, order.message, method
    )

    if (
        order.payment_binding_sha256 != expected_payment_binding
        or metadata.get("payment_binding_sha256")
            != expected_payment_binding
    ):
        raise BTCForeverError("Payment rail binding mismatch")

    valid = (
        intent.user_id == order.buyer_id
        and intent.purpose == "platform_service"
        and intent.amount == PRICE_USD
        and intent.currency == "USD"
        and intent.settlement_source == expected_source
        and intent.credit_package_id is None
        and product is not None
        and product.product_key == PRODUCT_KEY
        and product.fulfillment_type == SERVICE_KEY
        and product.mode == VendingProduct.MODE_PAY
        and product.settlement_mode
            == VendingProduct.SETTLEMENT_PLATFORM
        and metadata.get("service") == SERVICE_KEY
        and metadata.get("payment_method") == method
        and metadata.get("btc_forever_order_id") == str(order.pk)
        and metadata.get("binding_sha256") == order.binding_sha256
    )

    if not valid:
        raise BTCForeverError("Payment intent binding mismatch")


@transaction.atomic
def prepare_payment_intent(*, buyer, order_id, method='btc'):
    # No new commercial obligations while publication is disabled.
    for flag in (
        "BTC_FOREVER_ENABLED",
        "BTC_FOREVER_CHECKOUT_ENABLED",
        "BTC_FOREVER_PUBLICATION_ENABLED",
    ):
        if not getattr(settings, flag, False):
            raise BTCForeverError("BTC checkout unavailable")

    if not buyer.is_authenticated:
        raise BTCForeverError("Authentication required")

    if method not in PAYMENT_RAILS:
        raise BTCForeverError("Unsupported payment method")

    order = BTCForeverOrder.objects.select_for_update().get(
        pk=order_id,
        buyer_id=buyer.pk,
    )

    assert_approved(order)

    if order.payment_intent_id:
        if order.payment_method != method:
            raise BTCForeverError("Payment rail already bound")

        intent = order.payment_intent
        assert_payment_intent(order, intent)
        return intent

    if order.status != "approved":
        raise BTCForeverError("Order not eligible for payment")

    product = VendingProduct.objects.get(
        product_key=PRODUCT_KEY,
        fulfillment_type=SERVICE_KEY,
        price_usd=PRICE_USD,
        is_active=True,
    )

    # Freeze one rail for this order before creating its intent.
    order.payment_method = method
    order.payment_binding_sha256 = payment_binding(
        order.pk, order.buyer_id, order.message, method
    )

    # Existing vending service validates the platform seller.
    intent = create_vending_payment_intent(
        product=product,
        buyer=buyer,
        payment_method=method,
        purpose="platform_service",
        amount_usd=PRICE_USD,
        metadata={
            "service": SERVICE_KEY,
            "btc_forever_order_id": str(order.pk),
            "binding_sha256": order.binding_sha256,
            "payment_binding_sha256": order.payment_binding_sha256,
        },
    )

    assert_payment_intent(order, intent)

    order.payment_intent = intent
    order.status = "awaiting_payment"
    order.save(update_fields=[
        "payment_intent",
        "payment_method",
        "payment_binding_sha256",
        "status",
        "updated_at"
    ])

    return intent


@transaction.atomic
def bind_reported_settlement(intent):
    """Record pending independent verification, never confirmed payment."""

    intent = PaymentIntent.objects.select_for_update().get(
        pk=intent.pk
    )

    order = BTCForeverOrder.objects.select_for_update().get(
        payment_intent_id=intent.pk
    )

    assert_payment_intent(order, intent)

    if (
        intent.status != "settled"
        or not intent.paid_at
        or (
            order.payment_method in {"btc", "doge"}
            and not intent.btcpay_invoice_id
        )
        or (
            order.payment_method == "sui"
            and not intent.settlement_reference
        )
    ):
        raise BTCForeverError("Payment settlement not established")

    if order.status == "awaiting_payment":
        order.status = "payment_review"
        order.save(update_fields=["status", "updated_at"])

    elif order.status not in {
        "payment_review", "paid", "prepared",
        "submitted", "confirmed", "reorg",
    }:
        raise BTCForeverError("Invalid settlement transition")

    # Existing fulfillment dispatcher must leave this intent unsettled
    # with respect to delivery. Publication is independently qualified.
    return False


@transaction.atomic
def prepare_customer_checkout(
    *,
    buyer,
    request_id,
    message,
    consent,
    expected_binding,
    method,
):
    """Authorize the exact customer message and create a local intent.

    The HTTP caller must independently verify the signed preview token.
    This service does not create invoices, freeze external quotes,
    verify payments, sign transactions, or publish messages.
    """

    for flag in (
        "BTC_FOREVER_ENABLED",
        "BTC_FOREVER_CHECKOUT_ENABLED",
        "BTC_FOREVER_PUBLICATION_ENABLED",
    ):
        if not getattr(settings, flag, False):
            raise BTCForeverError("BTC checkout unavailable")

    if (
        not getattr(buyer, "is_authenticated", False)
        or not getattr(buyer, "is_active", False)
        or consent is not True
    ):
        raise BTCForeverError(
            "Authentication and consent required"
        )

    if not isinstance(method, str) or method not in PAYMENT_RAILS:
        raise BTCForeverError("Unsupported payment method")

    try:
        key = uuid.UUID(str(request_id))
        expected = order_binding(key, buyer.pk, message)
    except (ValueError, TypeError, AttributeError) as exc:
        raise BTCForeverError("Invalid checkout message") from exc

    if (
        not isinstance(expected_binding, str)
        or expected_binding != expected
    ):
        raise BTCForeverError("Customer message binding mismatch")

    try:
        order = create_review_order(
            buyer=buyer,
            request_id=key,
            message=message,
            consent=consent,
        )
    except get_user_model().DoesNotExist as exc:
        raise BTCForeverError("Active buyer required") from exc

    order = BTCForeverOrder.objects.select_for_update().get(
        pk=order.pk,
        buyer_id=buyer.pk,
    )

    assert_binding(order)

    if (
        order.customer_authorized_at is not None
        or order.customer_authorized_binding_sha256
    ):
        # Existing direct authorization must remain valid.
        assert_approved(order)

    else:
        # Neither rejected nor historically reviewed orders may
        # be silently converted to customer-authorized orders.
        if (
            order.status != "review"
            or order.reviewer_id
            or order.reviewed_at
            or order.approved_binding_sha256
            or order.payment_intent_id
            or order.payment_method
            or order.payment_binding_sha256
        ):
            raise BTCForeverError(
                "Order not eligible for direct checkout"
            )

        order.customer_authorized_at = timezone.now()
        order.customer_authorized_binding_sha256 = expected
        order.status = "approved"

        order.save(update_fields=[
            "customer_authorized_at",
            "customer_authorized_binding_sha256",
            "status",
            "updated_at",
        ])

        assert_approved(order)

    # Reuse the existing fixed-price, owner-scoped and rail-bound
    # platform payment intent. All writes roll back on failure.
    try:
        return prepare_payment_intent(
            buyer=buyer,
            order_id=order.pk,
            method=method,
        )
    except (
        VendingProduct.DoesNotExist,
        VendingProductError,
    ) as exc:
        raise BTCForeverError(
            "Platform checkout unavailable"
        ) from exc
