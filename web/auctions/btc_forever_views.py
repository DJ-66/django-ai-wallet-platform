"""BTC Forever development storefront; no commercial side effects."""

import uuid

from django.conf import settings
from django.http import Http404, HttpResponseNotAllowed, HttpResponseNotFound
from django.shortcuts import render, redirect, get_object_or_404
from django.core import signing
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.urls import reverse

from .btc_forever_services import BTCForeverError, create_review_order
from .models import BTCForeverOrder
from django.utils.translation import get_language_from_request
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from .btc_forever_contract import message_bytes
from .btc_forever_wall import (
    WALL_COPY, wall_context, public_receipt,
)
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_safe


COPY = {
    "en": {
        "network_heading": "Live Bitcoin network",
        "number_locale": "en-US",
        "open_fullscreen": "Full-screen Bitfeed",
        "live_waiting": "Waiting for live block data",
        "live_unavailable": "Live block data unavailable",
        "live_connected": "Live network · Estimate based on 10 minutes per block",
        "blocks_left": "Blocks remaining",
        "current_block": "Current block",
        "estimated_days": "Estimated days",
        "description": "The World Forgets. Bitcoin Remembers.",
        "history_line": "Nice Guys Rarely Make History.",
        "burn_cta": "Burn Your Message Into Bitcoin, Now !",
        "countdown": "Bitcoin Million Blocks Countdown!",
        "preset_label": "⚡ Need Inspiration?",
        "preset_placeholder": "Choose a message starter...",
        "preset_confirm": "Replace your current draft with this suggestion?",
        "preset_hint": "Edit any suggestion to make it yours.",
        "message_presets": ["They can tear down statues. Leave something harder to erase.  Fanz.to/BTC", "The world forgets. Bitcoin remembers.", "Nice guys rarely make history.", "History doesn't write itself.", "I came. I saw. I left a transaction.", "Your monuments need maintenance. Mine needs confirmations.", "Not famous yet. Just confirmed.", "I may be early. I'm not late to history.", "My words have better uptime than my alarm clock.", "Dear future archaeologist: we knew what we were doing. Mostly."],
        "message": "Your message",
        "wall_message": "Message",
        "wall_transactions": "# of Tx",
        "wall_txid": "TxID",
        "consent": "I understand that published Bitcoin messages are public and cannot be deleted by FANZ.",
        "privacy": "Do NOT include private or sensitive personal info.",
        "preview": "Preview message",
        "approved_preview": "Here's what your message will look like.",
        "invalid": "Enter a valid message of 1–75 UTF-8 bytes and accept the disclosure.",
        "payment_pending": "Checkout coming soon — BTC, DOGE and SUI.",
        "wall": "Messages on Bitcoin",
        "empty": "No verified publications yet.",
        "block": "Block",
        "transactions": "Transactions",
        "receipt": "Transaction",
    },
    "es": {
        "network_heading": "Red Bitcoin en vivo",
        "number_locale": "es-PY",
        "open_fullscreen": "Bitfeed en pantalla completa",
        "live_waiting": "Esperando datos de bloques en vivo",
        "live_unavailable": "Datos de bloques no disponibles",
        "live_connected": "Red en vivo · Estimación de 10 minutos por bloque",
        "blocks_left": "Bloques restantes",
        "current_block": "Bloque actual",
        "estimated_days": "Días estimados",
        "description": "El mundo olvida. Bitcoin recuerda.",
        "history_line": "Los buenos chicos rara vez hacen historia.",
        "burn_cta": "Graba tu mensaje en Bitcoin, ¡ahora!",
        "countdown": "¡Cuenta regresiva al millón de bloques de Bitcoin!",
        "preset_label": "⚡ ¿Necesitas inspiración?",
        "preset_placeholder": "Elige una frase...",
        "preset_confirm": "¿Reemplazar tu borrador actual por esta sugerencia?",
        "preset_hint": "Edita cualquier sugerencia para hacerla tuya.",
        "message_presets": ["Derriban estatuas. Deja algo más difícil de borrar. Fanz.to/BTC", "El mundo olvida. Bitcoin recuerda.", "Los buenos chicos rara vez hacen historia.", "La historia no se escribe sola.", "Vine. Vi. Dejé una transacción.", "Tus monumentos necesitan obras. El mío, confirmaciones.", "Aún sin fama. Pero confirmado.", "Llegué temprano. No llegué tarde a la historia.", "Mis palabras duran más que mi despertador.", "Querido arqueólogo del futuro: sabíamos lo que hacíamos. Casi."],
        "message": "Tu mensaje",
        "wall_message": "Mensaje",
        "wall_transactions": "# de Tx",
        "wall_txid": "TxID",
        "consent": "Entiendo que los mensajes publicados en Bitcoin son públicos y FANZ no puede eliminarlos.",
        "privacy": "No incluyas información personal privada o confidencial.",
        "preview": "Vista previa del mensaje",
        "approved_preview": "Así se verá tu mensaje.",
        "invalid": "Introduce un mensaje válido de 1–75 bytes UTF-8 y acepta el aviso.",
        "payment_pending": "Próximamente: pagos con BTC, DOGE y SUI.",
        "wall": "Mensajes en Bitcoin",
        "empty": "Todavía no hay publicaciones verificadas.",
        "block": "Bloque",
        "transactions": "Transacciones",
        "receipt": "Transacción",
    },
    "pt": {
        "network_heading": "Rede Bitcoin ao vivo",
        "number_locale": "pt-BR",
        "open_fullscreen": "Bitfeed em tela cheia",
        "live_waiting": "Aguardando dados de blocos ao vivo",
        "live_unavailable": "Dados de blocos indisponíveis",
        "live_connected": "Rede ao vivo · Estimativa de 10 minutos por bloco",
        "blocks_left": "Blocos restantes",
        "current_block": "Bloco atual",
        "estimated_days": "Dias estimados",
        "description": "O mundo esquece. Bitcoin lembra.",
        "history_line": "Os bonzinhos raramente fazem história.",
        "burn_cta": "Grave sua mensagem no Bitcoin, agora!",
        "countdown": "Contagem regressiva para um milhão de blocos do Bitcoin!",
        "preset_label": "⚡ Precisa de inspiração?",
        "preset_placeholder": "Escolha uma frase...",
        "preset_confirm": "Substituir seu rascunho atual por esta sugestão?",
        "preset_hint": "Edite qualquer sugestão para deixá-la com a sua cara.",
        "message_presets": ["Derrubam estátuas. Deixe algo mais difícil de apagar. Fanz.to/BTC", "O mundo esquece. Bitcoin lembra.", "Os bonzinhos raramente fazem história.", "A história não se escreve sozinha.", "Vim. Vi. Deixei uma transação.", "Seus monumentos precisam de obras. O meu, confirmações.", "Ainda sem fama. Mas confirmado.", "Cheguei cedo. Não cheguei tarde à história.", "Minhas palavras duram mais que meu despertador.", "Caro arqueólogo do futuro: sabíamos o que fazíamos. Quase."],
        "message": "Sua mensagem",
        "wall_message": "Mensagem",
        "wall_transactions": "# de Tx",
        "wall_txid": "TxID",
        "consent": "Entendo que as mensagens publicadas no Bitcoin são públicas e não podem ser apagadas pela FANZ.",
        "privacy": "Não inclua informações pessoais privadas ou confidenciais.",
        "preview": "Visualizar mensagem",
        "approved_preview": "Veja como ficará sua mensagem.",
        "invalid": "Digite uma mensagem válida de 1–75 bytes UTF-8 e aceite o aviso.",
        "payment_pending": "Em breve: pagamentos com BTC, DOGE e SUI.",
        "wall": "Mensagens no Bitcoin",
        "empty": "Ainda não há publicações verificadas.",
        "block": "Bloco",
        "transactions": "Transações",
        "receipt": "Transação",
    },
}


REVIEW_TOKEN_SALT = "btc-forever-review-v1"
REVIEW_TOKEN_MAX_AGE = 900

REVIEW_COPY = {
    "en": {
        "submit": "Submit message for approval",
        "heading": "Your publication request",
        "review": "Awaiting content approval. No payment has been taken.",
        "approved": "Message approved. Payment is not yet available.",
        "rejected": "Message not approved.",
        "other": "Your publication request is being processed.",
    },
    "es": {
        "submit": "Enviar mensaje para aprobación",
        "heading": "Tu solicitud de publicación",
        "review": "Pendiente de aprobación. No se ha realizado ningún pago.",
        "approved": "Mensaje aprobado. El pago aún no está disponible.",
        "rejected": "Mensaje no aprobado.",
        "other": "Tu solicitud de publicación está en proceso.",
    },
    "pt": {
        "submit": "Enviar mensagem para aprovação",
        "heading": "Sua solicitação de publicação",
        "review": "Aguardando aprovação. Nenhum pagamento foi realizado.",
        "approved": "Mensagem aprovada. O pagamento ainda não está disponível.",
        "rejected": "Mensagem não aprovada.",
        "other": "Sua solicitação de publicação está em processamento.",
    },
}


def review_intake_enabled():
    return all(
        getattr(settings, flag, False)
        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_CHECKOUT_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
        )
    )


def review_token(request, message):
    if not (
        review_intake_enabled()
        and request.user.is_authenticated
        and request.user.is_active
    ):
        return ""

    return signing.dumps(
        {
            "buyer": str(request.user.pk),
            "request_id": str(uuid.uuid4()),
            "message": message,
            "consent": True,
        },
        salt=REVIEW_TOKEN_SALT,
    )


def language(request):
    explicit = request.GET.get("lang", "")
    if explicit in COPY:
        return explicit
    current = get_language_from_request(request).split("-")[0]
    return current if current in COPY else "en"


def render_page(request, *, message="", consent=False,
                preview=False, error=False, status=200,
                review_order=None,
                checkout_info=None,
                checkout_unavailable=False):
    lang = language(request)

    context = {
        "btc_lang": lang,
        "btc_copy": COPY[lang],
        "btc_message": message,
        "btc_consent": consent,
        "btc_preview": preview,
        "btc_error": error,
        "btc_forever_profile": True,
        "btc_review_copy": REVIEW_COPY[lang],
        "btc_review_token": (
            review_token(request, message)
            if preview and consent and not error else ""
        ),
        "btc_review_order": review_order,
        "btc_direct_checkout_selected": direct_checkout_selected(),
        "btc_direct_checkout_enabled": direct_checkout_ui_enabled(),
        "btc_checkout_copy": CHECKOUT_COPY[lang],
        "btc_checkout_info": checkout_info,
        "btc_sui_wallet_controls": sui_wallet_controls(
            review_order,
            checkout_info,
        ),
        "btc_checkout_unavailable": checkout_unavailable,
        "btc_review_status": (
            REVIEW_COPY[lang].get(
                review_order.status,
                REVIEW_COPY[lang]["other"],
            )
            if review_order is not None else ""
        ),
        **wall_context(request, lang),
    }

    # Only an existing active FANZ-controlled BTC profile may
    # host the embedded official product. Never provision a user here.
    from .models import UserProfile

    try:
        official = UserProfile.objects.select_related("user").get(
            user__username__iexact="btc",
            user__is_active=True,
            is_platform_account=True,
        )
    except UserProfile.DoesNotExist:
        official = None

    if official is None:
        # Preserve the original qualified standalone preview.
        response = render(
            request,
            "auctions/btc_forever.html",
            context,
            status=status,
        )
    else:
        from .views import public_profile

        response = public_profile(
            request,
            username=official.user.username,
            btc_storefront_context=context,
            btc_status=status,
        )
    add_never_cache_headers(response)
    return response


def storefront(request):
    if not getattr(settings, "BTC_FOREVER_ENABLED", False):
        # Preserve any existing /BTC/ user profile when disabled.
        from .views import public_profile
        return public_profile(request, username="BTC")

    if request.method not in {"GET", "HEAD"}:
        return HttpResponseNotAllowed(["GET", "HEAD"])

    return render_page(request)


@require_POST
@csrf_protect
def preview_message(request):
    if not getattr(settings, "BTC_FOREVER_ENABLED", False):
        raise Http404

    messages = request.POST.getlist("message")
    consents = request.POST.getlist("consent")

    try:
        if len(messages) != 1 or consents != ["yes"]:
            raise ValueError("Invalid submission")
        message_bytes(messages[0])
    except ValueError:
        return render_page(request, error=True, status=400)

    # A format preview only. No order, payment, approval or DB write.
    response = render_page(
        request,
        message=messages[0],
        consent=True,
        preview=True,
    )
    response["Cache-Control"] = "no-store"
    return response




@require_POST
@csrf_protect
def submit_review(request):
    if direct_checkout_selected() or not review_intake_enabled():
        raise Http404

    if not request.user.is_authenticated or not request.user.is_active:
        return HttpResponseForbidden("Authentication required.")

    tokens = request.POST.getlist("review_token")

    if len(tokens) != 1 or len(tokens[0]) > 4096:
        return HttpResponseBadRequest("Invalid review request.")

    try:
        payload = signing.loads(
            tokens[0],
            salt=REVIEW_TOKEN_SALT,
            max_age=REVIEW_TOKEN_MAX_AGE,
        )
    except signing.BadSignature:
        return HttpResponseBadRequest(
            "Invalid or expired message preview."
        )

    if (
        not isinstance(payload, dict)
        or set(payload) != {
            "buyer", "request_id", "message", "consent"
        }
        or payload["consent"] is not True
    ):
        return HttpResponseBadRequest("Invalid review request.")

    if payload["buyer"] != str(request.user.pk):
        return HttpResponseForbidden("Invalid review owner.")

    try:
        order = create_review_order(
            buyer=request.user,
            request_id=payload["request_id"],
            message=payload["message"],
            consent=True,
        )
    except BTCForeverError:
        return HttpResponseBadRequest("Review request unavailable.")

    response = redirect(
        reverse("btc_forever_order", kwargs={"order_id": order.pk})
        + "?lang=" + language(request)
        + "#btc-review-order"
    )
    add_never_cache_headers(response)
    return response


@require_safe
def order_status(request, order_id):
    if not getattr(settings, "BTC_FOREVER_ENABLED", False):
        raise Http404

    if not request.user.is_authenticated or not request.user.is_active:
        raise Http404

    order = get_object_or_404(
        BTCForeverOrder,
        pk=order_id,
        buyer=request.user,
    )

    # Existing direct customers retain private order status
    # even if new commercial checkout is temporarily disabled.
    if (
        order.customer_authorized_at is None
        and not review_intake_enabled()
    ):
        raise Http404

    checkout_info = None
    checkout_unavailable = False

    if (
        direct_checkout_ui_enabled()
        and order.customer_authorized_at is not None
        and order.status == "awaiting_payment"
    ):
        from .btc_forever_checkout_transport import (
            read_provider_checkout,
        )

        try:
            checkout_info = read_provider_checkout(
                buyer=request.user,
                order_id=order.pk,
            )

            if checkout_info.get("quote"):
                from decimal import Decimal

                checkout_info["quote"]["amount_sui_display"] = format(
                    Decimal(
                        checkout_info["quote"]["amount_mist"]
                    ) / Decimal("1000000000"),
                    "f",
                )

        except BTCForeverError:
            checkout_unavailable = True

    return render_page(
        request,
        message=order.message,
        consent=True,
        review_order=order,
        checkout_info=checkout_info,
        checkout_unavailable=checkout_unavailable,
    )


@require_safe
def receipt(request, txid):
    row = public_receipt(txid)

    if row is None:
        response = HttpResponseNotFound("Receipt not available.")
        add_never_cache_headers(response)
        return response

    lang = language(request)

    response = render(
        request,
        "auctions/btc_forever_receipt.html",
        {
            "btc_lang": lang,
            "btc_copy": COPY[lang],
            "btc_wall_copy": WALL_COPY[lang],
            "receipt": row,
        },
    )

    add_never_cache_headers(response)
    return response


# Direct customer checkout is deliberately separate from the
# historical review-intake compatibility path.

from django.db import transaction as checkout_transaction
from django.views.decorators.cache import never_cache


CHECKOUT_COPY = {
    "en": {
        "preview_first": "Preview your message before choosing payment.",
        "choose": "Choose Your Payment Method",
        "heading": "Your Bitcoin Forever Order",
        "unavailable": "Checkout unavailable. Please do not send payment.",
        "resume": "Continue to Checkout",
        "quote_ready": "SUI quote prepared.",
        "wallet_pending": (
            "SUI wallet payment and verification are not available yet."
        ),
        "stale": "Message changed. Preview it again before payment.",
    },
    "es": {
        "preview_first": "Previsualiza tu mensaje antes de elegir el pago.",
        "choose": "Elige Tu Método de Pago",
        "heading": "Tu Pedido Bitcoin Forever",
        "unavailable": "Pago no disponible. No envíes fondos.",
        "resume": "Continuar al Pago",
        "quote_ready": "Cotización SUI preparada.",
        "wallet_pending": (
            "El pago con billetera SUI y su verificación aún no están disponibles."
        ),
        "stale": "Mensaje modificado. Previsualízalo otra vez antes de pagar.",
    },
    "pt": {
        "preview_first": "Visualize sua mensagem antes de escolher o pagamento.",
        "choose": "Escolha Sua Forma de Pagamento",
        "heading": "Seu Pedido Bitcoin Forever",
        "unavailable": "Pagamento indisponível. Não envie fundos.",
        "resume": "Continuar para o Pagamento",
        "quote_ready": "Cotação SUI preparada.",
        "wallet_pending": (
            "O pagamento com carteira SUI e a verificação ainda não estão disponíveis."
        ),
        "stale": "Mensagem alterada. Visualize novamente antes de pagar.",
    },
}


def direct_checkout_selected():
    return bool(getattr(
        settings,
        "BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED",
        False,
    ))


def direct_checkout_ui_enabled():
    return (
        direct_checkout_selected()
        and review_intake_enabled()
        and getattr(
            settings,
            "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
            False,
        )
    )


@checkout_transaction.non_atomic_requests
@never_cache
@require_POST
@csrf_protect
def submit_direct_checkout(request):
    if not direct_checkout_ui_enabled():
        raise Http404

    if (
        not request.user.is_authenticated
        or not request.user.is_active
    ):
        return HttpResponseForbidden(
            "Authentication required."
        )

    tokens = request.POST.getlist("review_token")
    methods = request.POST.getlist("payment_method")
    current_messages = request.POST.getlist("message")
    consents = request.POST.getlist("consent")

    if (
        len(tokens) != 1
        or not tokens[0]
        or len(tokens[0]) > 4096
        or len(methods) != 1
        or methods[0] not in {"btc", "doge", "sui"}
        or len(current_messages) != 1
        or consents != ["yes"]
    ):
        return HttpResponseBadRequest(
            "Invalid checkout request."
        )

    try:
        payload = signing.loads(
            tokens[0],
            salt=REVIEW_TOKEN_SALT,
            max_age=REVIEW_TOKEN_MAX_AGE,
        )

    except signing.BadSignature:
        return HttpResponseBadRequest(
            "Invalid or expired message preview."
        )

    if (
        not isinstance(payload, dict)
        or set(payload) != {
            "buyer", "request_id", "message", "consent"
        }
        or payload["consent"] is not True
        or not isinstance(payload["message"], str)
    ):
        return HttpResponseBadRequest(
            "Invalid checkout request."
        )

    if payload["buyer"] != str(request.user.pk):
        return HttpResponseForbidden(
            "Invalid checkout owner."
        )

    if current_messages[0] != payload["message"]:
        return HttpResponseBadRequest(
            "Message changed. Preview it again."
        )

    from .btc_forever_contract import order_binding
    from .btc_forever_services import prepare_customer_checkout
    from .btc_forever_checkout_transport import (
        prepare_provider_checkout,
    )

    try:
        key = uuid.UUID(str(payload["request_id"]))

        message_bytes(payload["message"])

        expected = order_binding(
            key,
            request.user.pk,
            payload["message"],
        )

        prepare_customer_checkout(
            buyer=request.user,
            request_id=key,
            message=payload["message"],
            consent=True,
            expected_binding=expected,
            method=methods[0],
        )

    except (BTCForeverError, ValueError, TypeError):
        return HttpResponseBadRequest(
            "Checkout unavailable."
        )

    status_url = (
        reverse("btc_forever_order", kwargs={"order_id": key})
        + "?lang=" + language(request)
        + "#btc-review-order"
    )

    try:
        result = prepare_provider_checkout(
            buyer=request.user,
            order_id=key,
        )

    except BTCForeverError:
        # Preserve the durable order and attempt.
        # Never silently repeat an ambiguous provider request.
        return redirect(status_url)

    if methods[0] in {"btc", "doge"}:
        return redirect(result["checkout_url"])

    # SUI quotes are owner-only. Wallet transfer and independent
    # settlement verification are qualified separately.
    return redirect(status_url)


def sui_wallet_controls(order, checkout_info):
    if (
        order is None
        or order.payment_method != "sui"
        or order.status != "awaiting_payment"
        or order.customer_authorized_at is None
        or order.payment_intent_id is None
    ):
        return None

    from .btc_forever_sui_checkout_views import (
        settlement_enabled,
        new_payment_enabled,
    )

    from .btc_forever_sui_verification import ATTEMPT

    if not settlement_enabled():
        return None

    metadata = order.payment_intent.metadata or {}

    if ATTEMPT in metadata:
        return {"recovery_only": True}

    if (
        new_payment_enabled()
        and checkout_info
        and checkout_info.get("quote")
    ):
        return {"recovery_only": False}

    return None
