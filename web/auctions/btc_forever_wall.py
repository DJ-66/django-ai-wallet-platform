"""Read-only presentation of operator-visible Bitcoin receipts."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import F, Q
from django.urls import reverse

from .btc_forever_contract import (
    message_bytes,
    message_digest,
    order_binding,
)
from .btc_forever_explorer import explorer_links
from .btc_forever_authorization import assert_authorized
from .btc_forever_services import BTCForeverError
from .models import BTCForeverOrder, BTCForeverPublication


PAGE_SIZE = 50

WALL_COPY = {
    "en": {
        "previous": "Previous",
        "next": "Next",
        "page": "Page",
        "of": "of",
        "receipt": "View receipt",
        "transaction": "Transaction ID",
        "back": "Back to Bitcoin Forever",
        "verified": "Last verified",
        "confirmations": "Confirmations when verified",
        "disabled": "The Bitcoin Forever Wall is not available yet.",
    },
    "es": {
        "previous": "Anterior",
        "next": "Siguiente",
        "page": "Página",
        "of": "de",
        "receipt": "Ver comprobante",
        "transaction": "ID de transacción",
        "back": "Volver a Bitcoin Forever",
        "verified": "Última verificación",
        "confirmations": "Confirmaciones al verificar",
        "disabled": "El muro de Bitcoin Forever aún no está disponible.",
    },
    "pt": {
        "previous": "Anterior",
        "next": "Próxima",
        "page": "Página",
        "of": "de",
        "receipt": "Ver comprovante",
        "transaction": "ID da transação",
        "back": "Voltar ao Bitcoin Forever",
        "verified": "Última verificação",
        "confirmations": "Confirmações na verificação",
        "disabled": "O mural Bitcoin Forever ainda não está disponível.",
    },
}


def wall_enabled():
    return (
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        and getattr(settings, "BTC_FOREVER_WALL_ENABLED", False)
    )


def public_receipt_policy():
    min_confirmations = getattr(
        settings,
        "BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS",
        1,
    )

    max_age_seconds = getattr(
        settings,
        "BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS",
        3600,
    )

    if not (
        type(min_confirmations) is int
        and min_confirmations >= 1
        and type(max_age_seconds) is int
        and 1 <= max_age_seconds <= 86400
    ):
        return None

    return min_confirmations, max_age_seconds


def approval_candidates(prefix=""):
    """Select potential legacy or customer-authorized receipts.

    This is only a database prefilter. Exact authorization,
    binding and durable payment claims must still be verified
    by assert_authorized before any receipt becomes public.
    """

    def fields(**values):
        return {
            prefix + key: value
            for key, value in values.items()
        }

    legacy = Q(**fields(
        reviewed_at__isnull=False,
        reviewer__isnull=False,
        approved_binding_sha256=F(
            prefix + "binding_sha256"
        ),
    ))

    customer = Q(**fields(
        customer_authorized_at__isnull=False,
        reviewer__isnull=True,
        reviewed_at__isnull=True,
    ))

    return legacy | customer


def eligible_publications():
    policy = public_receipt_policy()

    if policy is None:
        return BTCForeverPublication.objects.none()

    min_confirmations, max_age_seconds = policy
    now = timezone.now()

    return BTCForeverPublication.objects.filter(
        network="main",
        status="confirmed",
        visible=True,
        verified_at__isnull=False,
        verified_at__gte=now - timedelta(seconds=max_age_seconds),
        verified_at__lte=now,
        confirmations__gte=min_confirmations,
        block_height__gte=1,
        block_transaction_count__gte=1,
        block_tx_index__isnull=False,
        block_tx_index__lt=F("block_transaction_count"),
        txid__regex=r"^[0-9a-f]{64}$",
        block_hash__regex=r"^[0-9a-f]{64}$",
        order__status="confirmed",
        order__paid_at__isnull=False,
        binding_sha256=F("order__binding_sha256"),
    ).filter(
        approval_candidates("order__"),
    ).exclude(
        order__reviewer_id=F("order__buyer_id"),
    ).values(
        "txid", "block_hash", "block_height",
        "block_transaction_count", "block_tx_index",
        "confirmations", "verified_at", "message_sha256",
        "binding_sha256", "order_id", "order__buyer_id",
        "order__message",
    ).order_by(
        "-block_height", "-block_tx_index", "-txid",
    )


def public_row(row):
    policy = public_receipt_policy()

    if policy is None:
        return None

    min_confirmations, max_age_seconds = policy
    now = timezone.now()
    verified_at = row["verified_at"]

    if (
        verified_at is None
        or not 0 <= (now - verified_at).total_seconds() <= max_age_seconds
        or row["confirmations"] < min_confirmations
    ):
        return None

    message = row["order__message"]

    try:
        raw = message_bytes(message)

        if message_digest(message) != row["message_sha256"]:
            return None

        if order_binding(
            order_id=row["order_id"],
            buyer_id=row["order__buyer_id"],
            message=message,
        ) != row["binding_sha256"]:
            return None
    except ValueError:
        return None

    # Payment timestamps and confirmed publication status are
    # not sufficient authorization for public presentation.
    # Revalidate the durable server-side authorization record
    # and exact payment claims without contacting providers.
    order = (
        BTCForeverOrder.objects
        .select_related("payment_intent")
        .filter(
            pk=row["order_id"],
            buyer_id=row["order__buyer_id"],
            message=message,
            status="confirmed",
            paid_at__isnull=False,
            binding_sha256=row["binding_sha256"],
        )
        .filter(approval_candidates())
        .exclude(reviewer_id=F("buyer_id"))
        .first()
    )

    if order is None:
        return None

    try:
        assert_authorized(order)
    except (
        BTCForeverError,
        ObjectDoesNotExist,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        # Invalid or malformed stored authorization must not
        # expose payment details or become a public receipt.
        return None

    links = {
        "transaction_url": "",
        "block_url": "",
    }

    base = getattr(
        settings, "BTC_FOREVER_EXPLORER_BASE_URL", ""
    )

    if base:
        try:
            links = explorer_links(
                base, row["txid"], row["block_hash"]
            )
        except ValueError:
            # No unsafe or guessed external URL.
            pass

    # Explicit public allowlist: no order ID, buyer ID,
    # payment metadata, bindings or signed transaction.
    return {
        "message": message,
        "message_bytes": len(raw),
        "txid": row["txid"],
        "block_hash": row["block_hash"],
        "block_height": row["block_height"],
        "block_transaction_count": row["block_transaction_count"],
        "confirmations": row["confirmations"],
        "verified_at": row["verified_at"],
        "receipt_url": reverse(
            "btc_forever_receipt",
            kwargs={"txid": row["txid"]},
        ),
        **links,
    }


def wall_context(request, lang):
    context = {
        "btc_wall_enabled": wall_enabled(),
        "btc_wall_copy": WALL_COPY[lang],
        "btc_wall_rows": [],
        "btc_wall_previous": None,
        "btc_wall_next": None,
        "btc_wall_page": 1,
        "btc_wall_pages": 1,
    }

    if not context["btc_wall_enabled"]:
        return context

    try:
        requested = int(request.GET.get("wall_page", 1))
    except (TypeError, ValueError):
        requested = 1

    # Invalid receipts must not consume public page slots.
    # Stream the ordered records; retain only the requested
    # page and the last valid page for out-of-range requests.
    total = 0
    requested_rows = []
    last_rows = []

    for record in eligible_publications().iterator(chunk_size=200):
        row = public_row(record)

        if row is None:
            continue

        if total % PAGE_SIZE == 0:
            last_rows = []

        total += 1

        current_page = ((total - 1) // PAGE_SIZE) + 1

        last_rows.append(row)

        if current_page == requested:
            requested_rows.append(row)

    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    number = requested if 1 <= requested <= pages else pages

    rows = (
        requested_rows
        if number == requested
        else last_rows
    )

    context.update({
        "btc_wall_rows": rows,
        "btc_wall_page": number,
        "btc_wall_pages": pages,
        "btc_wall_previous": (
            number - 1 if number > 1 else None
        ),
        "btc_wall_next": (
            number + 1 if number < pages else None
        ),
    })

    return context


def public_receipt(txid):
    if not wall_enabled():
        return None

    row = eligible_publications().filter(txid=txid).first()

    return public_row(row) if row is not None else None
