"""Exact BTC Forever message contract. No payments or network access."""

import hashlib
import json
import unicodedata
from decimal import Decimal

PRICE_USD = Decimal("7.00")
MAX_MESSAGE_BYTES = 75
POLICY = "btc-forever-v1"
PRODUCT_KEY = "btc-forever-message"
SERVICE_KEY = "btc_forever_publication"

PAYMENT_RAILS = {
    "btc": ("btcpay", "BTC-CHAIN"),
    "doge": ("btcpay", "DOGE-CHAIN"),
    "sui": ("sui", "SUI-MAINNET"),
}

# Disallow directional overrides and isolates without rejecting
# legitimate accented characters or joined emoji.
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069"
)


def message_bytes(message):
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Message required")

    if any(
        unicodedata.category(ch) in {"Cc", "Cs"}
        or ch in BIDI_CONTROLS
        for ch in message
    ):
        raise ValueError("Unsupported control character")

    try:
        data = message.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise ValueError("Invalid UTF-8 message") from exc

    if not 1 <= len(data) <= MAX_MESSAGE_BYTES:
        raise ValueError("Message exceeds byte limit")

    # No stripping, rewriting or Unicode normalization.
    return data


def message_digest(message):
    return hashlib.sha256(message_bytes(message)).hexdigest()


def order_binding(order_id, buyer_id, message):
    payload = {
        "policy": POLICY,
        "order_id": str(order_id),
        "buyer_id": str(buyer_id),
        "message_hex": message_bytes(message).hex(),
        "price_usd": str(PRICE_USD),
        "publication_chain": "bitcoin",
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def op_return_script(message):
    """Construct one minimal data push, not an entire transaction."""

    data = message_bytes(message)

    # A single direct push of at most 75 bytes.
    return bytes([0x6A, len(data)]) + data


def payment_binding(order_id, buyer_id, message, method):
    if method not in PAYMENT_RAILS:
        raise ValueError("Unsupported BTC Forever payment rail")

    provider, rail = PAYMENT_RAILS[method]

    payload = {
        "order_binding": order_binding(
            order_id, buyer_id, message
        ),
        "payment_method": method,
        "settlement_source": provider,
        "payment_rail": rail,
    }

    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()
