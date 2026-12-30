"""Customer-owned SUI wallet proof and settlement endpoints.

No operator approval, client-controlled payment amount, or publication.
Uses the existing independent SUI wallet/checkpoint authorization engine.
"""

import re

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from .btc_forever_authorization import authorize_sui
from .btc_forever_checkout_transport import (
    ATTEMPT_KEY,
    attempt_identity,
    read_provider_checkout,
)
from .btc_forever_services import (
    BTCForeverError,
    assert_payment_intent,
)
from .btc_forever_sui_verification import (
    ATTEMPT,
    address,
    begin_sui_attempt,
    proof_message,
    quote_snapshot,
)
from .models import BTCForeverOrder, PaymentIntent


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def failure(status, message):
    return JsonResponse(
        {"ok": False, "error": message},
        status=status,
    )


def settlement_enabled():
    return all(
        getattr(settings, flag, False)
        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_SUI_WALLET_ENABLED",
            "BTC_FOREVER_SUI_VERIFICATION_ENABLED",
            "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED",
        )
    )


def new_payment_enabled():
    return settlement_enabled() and all(
        getattr(settings, flag, False)
        for flag in (
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
            "BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED",
        )
    )


def authenticated(request):
    return (
        request.user.is_authenticated
        and request.user.is_active
    )


def field(request, name, *, maximum):
    values = request.POST.getlist(name)

    require(
        len(values) == 1
        and 0 < len(values[0]) <= maximum,
        "Invalid payment request",
    )

    return values[0]


def payment_identity(request):
    payer = address(
        field(request, "payer_address", maximum=66)
    )

    digest = field(
        request, "tx_digest", maximum=44
    )

    require(
        bool(re.fullmatch(
            r"[1-9A-HJ-NP-Za-km-z]{32,44}",
            digest,
        )),
        "Invalid transaction digest",
    )

    return payer, digest


def owned_sui_order(request, order_id):
    order = (
        BTCForeverOrder.objects
        .select_related(
            "payment_intent",
            "payment_intent__vending_product",
        )
        .filter(
            pk=order_id,
            buyer_id=request.user.pk,
            buyer__is_active=True,
        )
        .first()
    )

    require(
        order is not None
        and order.payment_intent_id is not None
        and order.payment_method == "sui"
        and order.customer_authorized_at is not None,
        "SUI checkout unavailable",
    )

    intent = order.payment_intent

    assert_payment_intent(order, intent)

    snapshot = quote_snapshot(order, intent)

    metadata = intent.metadata or {}
    provider_attempt = metadata.get(ATTEMPT_KEY)

    expected = attempt_identity(
        order, intent, snapshot["recipient"]
    )

    require(
        isinstance(provider_attempt, dict)
        and provider_attempt.get("state") == "completed"
        and all(
            provider_attempt.get(key) == value
            for key, value in expected.items()
        ),
        "Provider checkout binding mismatch",
    )

    return order, intent


@never_cache
@require_POST
@csrf_protect
def begin_wallet_payment(request, order_id):
    if not new_payment_enabled():
        return failure(404, "SUI checkout unavailable.")

    if not authenticated(request):
        return failure(403, "Authentication required.")

    try:
        payer = address(
            field(request, "payer_address", maximum=66)
        )

        with transaction.atomic():
            result = read_provider_checkout(
                buyer=request.user,
                order_id=order_id,
            )

            require(
                result["payment_method"] == "sui",
                "SUI checkout required",
            )

            snapshot = result["quote"]

            intent = PaymentIntent.objects.select_for_update().get(
                pk=result["intent_id"]
            )

            existing = ATTEMPT in (intent.metadata or {})

            attempt = begin_sui_attempt(
                buyer=request.user,
                order_id=order_id,
                payer_address=payer,
                expected_recipient=snapshot["recipient"],
                expected_amount=snapshot["amount_mist"],
            )

        response = {
            "ok": True,
            "order_id": str(order_id),
            "payer_address": attempt["payer_address"],
            "network": "mainnet",
            "can_submit_wallet_payment": not existing,
            "recovery_only": existing,
        }

        # Reopening an existing payment attempt must not invite
        # another wallet transfer.
        if not existing:
            response.update({
                "recipient_address": attempt["recipient"],
                "amount_mist": attempt["amount_mist"],
                "expires_at": attempt["expires_at"],
            })

        return JsonResponse(response)

    except (
        BTCForeverError,
        BTCForeverOrder.DoesNotExist,
        PaymentIntent.DoesNotExist,
    ):
        return failure(400, "SUI payment unavailable.")


@never_cache
@require_POST
@csrf_protect
def wallet_payment_proof(request, order_id):
    if not settlement_enabled():
        return failure(404, "SUI verification unavailable.")

    if not authenticated(request):
        return failure(403, "Authentication required.")

    try:
        payer, digest = payment_identity(request)

        order, intent = owned_sui_order(
            request, order_id
        )

        message = proof_message(
            order, intent, digest, payer
        )

        return JsonResponse({
            "ok": True,
            "order_id": str(order.pk),
            "payer_address": payer,
            "message": message,
        })

    except BTCForeverError:
        return failure(400, "SUI proof unavailable.")


@never_cache
@require_POST
@csrf_protect
def verify_wallet_payment(request, order_id):
    if not settlement_enabled():
        return failure(404, "SUI verification unavailable.")

    if not authenticated(request):
        return failure(403, "Authentication required.")

    try:
        payer, digest = payment_identity(request)

        signature = field(
            request, "signature", maximum=16384
        )

        order, intent = owned_sui_order(
            request, order_id
        )

        # Bind the exact proof to the frozen customer attempt.
        proof_message(order, intent, digest, payer)

        authorize_sui(
            buyer=request.user,
            order_id=order.pk,
            tx_digest=digest,
            payer_address=payer,
            signature=signature,
        )

        order.refresh_from_db()

        return JsonResponse({
            "ok": True,
            "order_id": str(order.pk),
            "status": order.status,
        })

    except BTCForeverError:
        return failure(
            400,
            "Payment not verified. Do not send payment again.",
        )
