"""BTC Forever development storefront; no commercial side effects."""

from django.conf import settings
from django.http import Http404, HttpResponseNotAllowed, HttpResponseNotFound
from django.shortcuts import render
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
        "demo_data": "Illustrative data — not live",
        "blocks_left": "Blocks remaining",
        "current_block": "Current block (example)",
        "estimated_days": "Estimated days",
        "description": "Your words. Bitcoin. Forever.",
        "countdown": "The road to Bitcoin block 1,000,000",
        "live_pending": "Live Bitcoin visualization is not connected.",
        "message": "Your message",
        "consent": "I understand that published Bitcoin messages are public and cannot be deleted by FANZ.",
        "privacy": "Do not include private or sensitive personal information.",
        "preview": "Preview message",
        "approved_preview": "Message format verified. Content approval is still required.",
        "invalid": "Enter a valid message of 1–75 UTF-8 bytes and accept the disclosure.",
        "payment_pending": "Checkout coming soon — BTC, DOGE and SUI.",
        "wall": "Messages on Bitcoin",
        "empty": "No verified publications yet.",
        "block": "Block",
        "transactions": "Transactions",
        "receipt": "Transaction",
    },
    "es": {
        "demo_data": "Datos ilustrativos — no en vivo",
        "blocks_left": "Bloques restantes",
        "current_block": "Bloque actual (ejemplo)",
        "estimated_days": "Días estimados",
        "description": "Tus palabras. Bitcoin. Para siempre.",
        "countdown": "Camino al bloque 1.000.000 de Bitcoin",
        "live_pending": "La visualización de Bitcoin aún no está conectada.",
        "message": "Tu mensaje",
        "consent": "Entiendo que los mensajes publicados en Bitcoin son públicos y FANZ no puede eliminarlos.",
        "privacy": "No incluyas información personal privada o confidencial.",
        "preview": "Vista previa del mensaje",
        "approved_preview": "Formato verificado. El contenido aún requiere aprobación.",
        "invalid": "Introduce un mensaje válido de 1–75 bytes UTF-8 y acepta el aviso.",
        "payment_pending": "Próximamente: pagos con BTC, DOGE y SUI.",
        "wall": "Mensajes en Bitcoin",
        "empty": "Todavía no hay publicaciones verificadas.",
        "block": "Bloque",
        "transactions": "Transacciones",
        "receipt": "Transacción",
    },
    "pt": {
        "demo_data": "Dados ilustrativos — não ao vivo",
        "blocks_left": "Blocos restantes",
        "current_block": "Bloco atual (exemplo)",
        "estimated_days": "Dias estimados",
        "description": "Suas palavras. Bitcoin. Para sempre.",
        "countdown": "Rumo ao bloco 1.000.000 do Bitcoin",
        "live_pending": "A visualização do Bitcoin ainda não está conectada.",
        "message": "Sua mensagem",
        "consent": "Entendo que as mensagens publicadas no Bitcoin são públicas e não podem ser apagadas pela FANZ.",
        "privacy": "Não inclua informações pessoais privadas ou confidenciais.",
        "preview": "Visualizar mensagem",
        "approved_preview": "Formato verificado. O conteúdo ainda requer aprovação.",
        "invalid": "Digite uma mensagem válida de 1–75 bytes UTF-8 e aceite o aviso.",
        "payment_pending": "Em breve: pagamentos com BTC, DOGE e SUI.",
        "wall": "Mensagens no Bitcoin",
        "empty": "Ainda não há publicações verificadas.",
        "block": "Bloco",
        "transactions": "Transações",
        "receipt": "Transação",
    },
}


def language(request):
    explicit = request.GET.get("lang", "")
    if explicit in COPY:
        return explicit
    current = get_language_from_request(request).split("-")[0]
    return current if current in COPY else "en"


def render_page(request, *, message="", consent=False,
                preview=False, error=False, status=200):
    lang = language(request)

    # Demonstration values only. Never represent them as live chain state.
    demo_height = 879_061
    demo_remaining = 1_000_000 - demo_height

    def number(value):
        result = f"{value:,}"
        return result if lang == "en" else result.replace(",", ".")

    context = {
        "btc_lang": lang,
        "btc_copy": COPY[lang],
        "btc_message": message,
        "btc_consent": consent,
        "btc_preview": preview,
        "btc_error": error,
        "btc_forever_profile": True,
        "btc_demo_height": number(demo_height),
        "btc_demo_remaining": number(demo_remaining),
        "btc_demo_days": (demo_remaining + 143) // 144,
        "btc_demo_progress": "87.9061",
        "btc_demo_blocks": range(4),
        "btc_demo_tiles": (
            1, 3, 2, 1, 4, 2, 1, 3,
            2, 1, 4, 3, 1, 2, 3, 2,
            3, 4, 1, 2, 4, 1, 2, 3,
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
