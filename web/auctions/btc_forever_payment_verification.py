"""Read-only BTC Forever BTCPay reconciliation.

Provider evidence alone never authorizes publication.
No settlement writes, wallet calls or broadcasting.
"""

from decimal import Decimal, InvalidOperation

from django.conf import settings

from .btcpay import (
    BTCPayError,
    get_invoice,
    get_invoice_payment_methods,
    verify_btcpay_intent_payment_method,
)

from .btc_forever_contract import PRICE_USD
from .btc_forever_services import (
    BTCForeverError,
    assert_payment_intent,
)
from .models import BTCForeverOrder


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def amount(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BTCForeverError(
            "Invalid provider payment amount"
        ) from exc

    require(result.is_finite(), "Nonfinite payment amount")
    require(result >= 0, "Negative payment amount")

    return result


def verify_provider_report(order, invoice, methods):
    return _verify_provider_report(
        order, invoice, methods, reverify=False
    )


def _verify_provider_report(order, invoice, methods, *, reverify):
    intent = order.payment_intent

    require(intent is not None, "Payment intent required")
    assert_payment_intent(order, intent)

    require(
        order.payment_method in {"btc", "doge"},
        "Dedicated SUI verification required",
    )

    if reverify:
        # Existing authorization must already be durable.
        # This branch never creates or updates authorization.
        from .btc_forever_authorization import assert_authorized

        assert_authorized(order)

    else:
        require(
            order.status == "payment_review"
            and intent.status == "settled"
            and intent.paid_at is not None,
            "Reported settlement review required",
        )

    require(
        bool(intent.btcpay_invoice_id),
        "Invoice identity required",
    )

    require(
        isinstance(invoice, dict),
        "Invalid provider invoice",
    )

    require(
        invoice.get("id") == intent.btcpay_invoice_id,
        "Invoice identity mismatch",
    )

    require(
        invoice.get("storeId") == settings.BTCPAY_STORE_ID
        and bool(settings.BTCPAY_STORE_ID),
        "Provider store mismatch",
    )

    require(
        invoice.get("status") == "Settled"
        and invoice.get("additionalStatus") == "None",
        "Invoice not cleanly settled",
    )

    require(
        invoice.get("currency") == "USD"
        and amount(invoice.get("amount")) == PRICE_USD,
        "Invoice price mismatch",
    )

    metadata = invoice.get("metadata")

    require(
        isinstance(metadata, dict),
        "Invoice metadata required",
    )

    require(
        str(metadata.get("payment_intent_id"))
            == str(intent.pk)
        and metadata.get("purpose") == intent.purpose
        and metadata.get("source") == "FANZ"
        and metadata.get("payment_method")
            == order.payment_method,
        "Invoice metadata binding mismatch",
    )

    require(
        isinstance(methods, list)
        and all(isinstance(m, dict) for m in methods),
        "Invalid payment methods",
    )

    try:
        rail = verify_btcpay_intent_payment_method(
            intent,
            payment_methods=methods,
        )
    except BTCPayError as exc:
        raise BTCForeverError(
            "Provider payment rail mismatch"
        ) from exc

    selected = [
        m for m in methods
        if m.get("paymentMethodId") == rail
    ]

    require(
        len(selected) == 1,
        "Ambiguous payment rail",
    )

    for method in methods:
        payments = method.get("payments")

        require(
            isinstance(payments, list),
            "Invalid provider payment records",
        )

        if method.get("paymentMethodId") != rail:
            require(
                not payments,
                "Unexpected payment rail activity",
            )

    selected = selected[0]
    payments = selected["payments"]

    require(bool(payments), "No settled payment records")

    require(
        selected.get("currency")
            == order.payment_method.upper(),
        "Payment currency mismatch",
    )

    seen = set()
    total = Decimal("0")

    for payment in payments:
        require(
            isinstance(payment, dict)
            and payment.get("status") == "Settled",
            "Payment not settled",
        )

        identity = payment.get("id")

        require(
            isinstance(identity, str)
            and bool(identity.strip())
            and identity not in seen,
            "Missing or duplicate payment identity",
        )

        seen.add(identity)

        value = amount(payment.get("value"))
        require(value > 0, "Zero payment value")
        total += value

    required = amount(selected.get("amount"))
    paid = amount(selected.get("paymentMethodPaid"))

    require(
        required > 0
        and total == paid
        and paid >= required
        and amount(selected.get("due")) == 0,
        "Payment amount not reconciled",
    )

    return {
        "provider": "btcpay",
        "invoice_id": intent.btcpay_invoice_id,
        "intent_id": intent.pk,
        "order_id": str(order.pk),
        "binding_sha256": order.binding_sha256,
        "payment_binding_sha256":
            order.payment_binding_sha256,
        "rail": rail,
        "amount_usd": str(PRICE_USD),
        "received": str(total),
        "payment_ids": sorted(seen),
        "provider_verified": True,
        "chain_verified": False,
        "publication_authorized": False,
    }


def reconcile_btcpay_provider(*, order_id):
    """Re-fetch provider evidence without changing database state."""

    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        and getattr(
            settings,
            "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED",
            False,
        ),
        "Payment verification disabled",
    )

    order = (
        BTCForeverOrder.objects
        .select_related(
            "payment_intent",
            "payment_intent__vending_product",
        )
        .get(pk=order_id)
    )

    intent = order.payment_intent

    require(intent is not None, "Payment intent required")
    assert_payment_intent(order, intent)

    require(
        order.payment_method in {"btc", "doge"},
        "Dedicated SUI verification required",
    )

    require(
        order.status == "payment_review"
        and intent.status == "settled"
        and intent.paid_at is not None
        and bool(intent.btcpay_invoice_id),
        "Reported settlement review required",
    )

    try:
        invoice = get_invoice(intent.btcpay_invoice_id)
        methods = get_invoice_payment_methods(
            intent.btcpay_invoice_id
        )
    except BTCPayError as exc:
        raise BTCForeverError(
            "Provider verification unavailable"
        ) from exc

    return verify_provider_report(order, invoice, methods)
