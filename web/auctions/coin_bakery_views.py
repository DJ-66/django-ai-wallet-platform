import re
from decimal import Decimal

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from .coin_bakery_services import (
    CoinBakeryError, PRODUCT_KEY, SERVICE_KEY,
    create_bakery_order, order_binding,
    begin_bakery_sui_attempt, bakery_sui_proof_message,
    verify_bakery_sui_order,
)
from django.db import transaction
from .models import CoinBakeryOrder, PaymentIntent
from .vending_services import (
    VendingProductError, prepare_vending_checkout,
)


def _bakery_order_redirect(request, order_id):
    lang = request.GET.get("lang", "").strip().lower()
    url = reverse("coin_bakery_order", kwargs={"order_id": order_id})

    if lang in {"en", "es", "pt"}:
        url += "?lang=" + lang

    return redirect(url)


def _owned_order(request, order_id):
    return get_object_or_404(
        CoinBakeryOrder.objects.select_related(
            "asset", "payment_intent", "payment_intent__vending_product",
        ),
        pk=order_id,
        buyer=request.user,
    )


@login_required
@require_POST
@csrf_protect
def start_order(request):
    if not getattr(settings, "COIN_BAKERY_V2_ENABLED", False):
        return redirect("sui_coin_bakery")

    artwork = request.FILES.get("artwork")

    if artwork is None:
        messages.error(request, "Upload a coin image.")
        return redirect("sui_coin_bakery")

    try:
        order = create_bakery_order(
            buyer=request.user,
            name=request.POST.get("name"),
            symbol=request.POST.get("symbol"),
            description=request.POST.get("description"),
            recipient_address=request.POST.get("recipient_address"),
            payment_method=request.POST.get("payment_method"),
            artwork=artwork,
        )
    except (CoinBakeryError, VendingProductError) as exc:
        messages.error(request, str(exc))
        return redirect("sui_coin_bakery")

    return _bakery_order_redirect(request, order.pk)


@login_required
@require_http_methods(["GET", "HEAD"])
def order_detail(request, order_id):
    order = _owned_order(request, order_id)
    intent = order.payment_intent
    method = (intent.metadata or {}).get("payment_method") if intent else ""

    sui_context = bakery_wallet_context(order, intent)

    return render(request, "auctions/coin_bakery_order.html", {
        **sui_context,
        "order": order,
        "intent": intent,
        "method": method,
        "can_prepare": bool(
            intent
            and not sui_context.get("bakery_sui_quote")
            and order.status == CoinBakeryOrder.STATUS_AWAITING
            and intent.status in {"created", "invoice_created"}
            and "bakery_sui_attempt" not in (intent.metadata or {})
            and (
                method != "sui"
                or getattr(settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False)
            )
        ),
    })


@login_required
@require_POST
@csrf_protect
@transaction.atomic
def prepare_order_payment(request, order_id):
    order = _owned_order(request, order_id)
    intent = (
        PaymentIntent.objects.select_for_update().get(
            pk=order.payment_intent_id
        )
        if order.payment_intent_id else None
    )
    metadata = (intent.metadata or {}) if intent else {}
    method = metadata.get("payment_method")

    valid = bool(
        intent
        and intent.user_id == request.user.pk
        and intent.purpose == "platform_service"
        and intent.amount == order.price_usd
        and intent.currency == "USD"
        and intent.vending_product
        and intent.vending_product.product_key == PRODUCT_KEY
        and intent.vending_product.fulfillment_type == SERVICE_KEY
        and metadata.get("service") == SERVICE_KEY
        and metadata.get("bakery_order_id") == str(order.pk)
        and metadata.get("binding_sha256") == order.binding_sha256
        and order.binding_sha256 == order_binding(order)
        and method in {"sui", "btc", "doge"}
        and order.status == CoinBakeryOrder.STATUS_AWAITING
        and intent.status in {"created", "invoice_created"}
    )

    if not valid or "bakery_sui_attempt" in metadata:
        messages.error(request, "This order cannot start another payment.")
        return _bakery_order_redirect(request, order.pk)

    if method == "sui" and not getattr(
        settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False
    ):
        messages.info(request, "SUI wallet checkout is not enabled yet.")
        return _bakery_order_redirect(request, order.pk)

    try:
        intent = prepare_vending_checkout(payment_intent=intent)
    except VendingProductError:
        messages.error(
            request,
            "Unable to prepare payment. Your existing order is preserved.",
        )
        return _bakery_order_redirect(request, order.pk)

    if method in {"btc", "doge"} and intent.btcpay_checkout_link:
        return redirect(intent.btcpay_checkout_link)

    return _bakery_order_redirect(request, order.pk)


def bakery_wallet_context(order, intent):
    from .sui_quote_services import _parse_quote_datetime, SuiPaymentQuoteError

    context = {}
    if not (
        getattr(settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False)
        and intent
        and order.status == CoinBakeryOrder.STATUS_AWAITING
        and intent.user_id == order.buyer_id
        and intent.amount == order.price_usd
        and intent.settlement_source == PaymentIntent.SETTLEMENT_SUI
        and order.binding_sha256 == order_binding(order)
    ):
        return context

    metadata = intent.metadata or {}

    if metadata.get("service") != SERVICE_KEY:
        return context

    attempt = metadata.get("bakery_sui_attempt")
    if isinstance(attempt, dict):
        context["bakery_sui_recovery"] = True
        context["bakery_sui_payer"] = attempt.get("payer_address", "")
        return context

    if intent.status not in {"created", "invoice_created"}:
        return context

    try:
        quoted = _parse_quote_datetime(metadata["sui_quoted_at"])
        expires = _parse_quote_datetime(metadata["sui_quote_expires_at"])
        amount = int(metadata["sui_required_mist"])
        recipient = metadata["sui_recipient_address"]
    except (KeyError, ValueError, TypeError, SuiPaymentQuoteError):
        return context

    if not (
        quoted <= timezone.now() < expires
        and amount > 0
        and isinstance(recipient, str)
        and re.fullmatch(r"0x[0-9a-f]{64}$", recipient)
    ):
        return context

    context["bakery_sui_quote"] = {
        "recipient": recipient,
        "amount_mist": str(amount),
        "amount_sui": format(Decimal(amount) / Decimal(10**9), "f"),
        "expires_at": expires.isoformat(),
    }
    return context


@login_required
@require_POST
@csrf_protect
def bakery_sui_begin(request, order_id):
    _owned_order(request, order_id)

    try:
        result = begin_bakery_sui_attempt(
            buyer=request.user,
            order_id=order_id,
            payer_address=request.POST.get("payer_address"),
            expected_recipient=request.POST.get("recipient", ""),
            expected_amount=request.POST.get("amount_mist", ""),
        )
    except CoinBakeryError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    return JsonResponse(result)


@login_required
@require_POST
@csrf_protect
def bakery_sui_message(request, order_id):
    order = _owned_order(request, order_id)
    intent = order.payment_intent

    if not (
        getattr(settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False)
        and intent
    ):
        return JsonResponse({"error": "Checkout unavailable."}, status=400)

    metadata = intent.metadata or {}
    attempt = metadata.get("bakery_sui_attempt")
    digest = request.POST.get("tx_digest", "").strip()
    payer = request.POST.get("payer_address", "").strip().lower()

    if not (
        isinstance(attempt, dict)
        and attempt.get("payer_address") == payer
        and re.fullmatch(r"0x[0-9a-f]{64}$", payer)
        and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", digest)
        and order.binding_sha256 == order_binding(order)
    ):
        return JsonResponse({"error": "Invalid payment proof."}, status=400)

    return JsonResponse({
        "message": bakery_sui_proof_message(order, intent, digest, payer)
    })


@login_required
@require_POST
@csrf_protect
def bakery_sui_verify(request, order_id):
    from .sui_payment_services import SuiPaymentSettlementError

    _owned_order(request, order_id)

    try:
        intent, _ = verify_bakery_sui_order(
            buyer=request.user,
            order_id=order_id,
            tx_digest=request.POST.get("tx_digest"),
            payer_address=request.POST.get("payer_address"),
            signature=request.POST.get("signature"),
        )
    except (CoinBakeryError, SuiPaymentSettlementError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    return JsonResponse({
        "status": intent.status,
        "order_url": reverse("coin_bakery_order", args=[order_id]),
    })
