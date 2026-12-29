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
        "burn_cta": "Burn Your Message Into Bitcoin.",
        "countdown": "Bitcoin Million Block Countdown!",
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
        "burn_cta": "Graba tu mensaje en Bitcoin.",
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
        "burn_cta": "Grave sua mensagem no Bitcoin.",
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

    context = {
        "btc_lang": lang,
        "btc_copy": COPY[lang],
        "btc_message": message,
        "btc_consent": consent,
        "btc_preview": preview,
        "btc_error": error,
        "btc_forever_profile": True,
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
