"""Independent paid Bakery orders. No blockchain execution occurs here."""

import hashlib
import io
import json
import re
import uuid
import warnings
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from PIL import Image, ImageOps

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction

from .models import (
    CoinBakeryOrder,
    EconomyAsset,
    PaymentIntent,
    VendingProduct,
)
from .vending_services import (
    EXTERNAL_PAY_METHODS,
    SETTLEMENT_SOURCE_BY_PAYMENT_METHOD,
    create_vending_payment_intent,
)

PRICE_USD = Decimal("20.00")
DECIMALS = 6
SUPPLY_BASE_UNITS = 21_000_000_000_000
PRODUCT_KEY = "sui-coin-bakery-creation"
SERVICE_KEY = "coin_bakery_creation"
POLICY = "bakery-v2"


class CoinBakeryError(RuntimeError):
    pass


def normalize_artwork(upload):
    max_bytes = 5 * 1024 * 1024
    raw = upload.read(max_bytes + 1)

    if not raw or len(raw) > max_bytes:
        raise CoinBakeryError("Artwork must be no larger than 5 MB.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)

            with Image.open(io.BytesIO(raw)) as original:
                if original.format not in {"PNG", "JPEG", "WEBP"}:
                    raise CoinBakeryError("Use PNG, JPEG or WebP artwork.")

                if getattr(original, "n_frames", 1) != 1:
                    raise CoinBakeryError("Animated artwork is unsupported.")

                if max(original.size) > 4096:
                    raise CoinBakeryError("Artwork dimensions are too large.")

                image = ImageOps.exif_transpose(original).convert("RGBA")
                image.thumbnail((1024, 1024))

                clean = Image.new("RGBA", image.size)
                clean.paste(image)

                output = io.BytesIO()
                clean.save(output, format="PNG", optimize=True)

    except CoinBakeryError:
        raise
    except Exception as exc:
        raise CoinBakeryError("Invalid artwork image.") from exc

    data = output.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def public_artwork_url(image):
    origin = getattr(settings, "COIN_BAKERY_PUBLIC_MEDIA_ORIGIN", "")
    base = urlsplit(origin)

    if (
        base.scheme != "https"
        or not base.hostname
        or base.username is not None
        or base.password is not None
        or base.path not in ("", "/")
        or base.query or base.fragment
    ):
        raise CoinBakeryError("Coin artwork hosting is not configured.")

    result = urljoin(origin.rstrip("/") + "/", image.url)
    target = urlsplit(result)

    if (
        target.scheme != "https"
        or target.netloc != base.netloc
        or len(result.encode("utf-8")) > 512
    ):
        raise CoinBakeryError("Invalid public artwork location.")

    return result


def order_binding(order):
    asset = order.asset

    payload = {
        "order": str(order.pk),
        "buyer": order.buyer_id,
        "asset": asset.pk,
        "name": asset.name,
        "symbol": asset.symbol,
        "description": order.description,
        "recipient": order.recipient_address,
        "image_sha256": order.image_sha256,
        "image_url": order.image_url,
        "price": str(order.price_usd),
        "decimals": asset.decimals,
        "supply": asset.genesis_supply_base_units,
        "policy": POLICY,
    }

    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


def create_bakery_order(*, buyer, name, symbol, description,
                        recipient_address, payment_method, artwork):

    if not getattr(settings, "COIN_BAKERY_CREATION_ENABLED", False):
        raise CoinBakeryError("New coin creation is not enabled.")

    if not buyer.is_authenticated:
        raise CoinBakeryError("Authentication required.")

    method = str(payment_method or "").strip().lower()
    if method not in EXTERNAL_PAY_METHODS:
        raise CoinBakeryError("Choose SUI, BTC or DOGE.")

    name = str(name or "").strip()
    symbol = str(symbol or "").strip().upper()
    description = str(description or "").strip()
    recipient = str(recipient_address or "").strip().lower()

    if not 1 <= len(name) <= 64:
        raise CoinBakeryError("Invalid coin name.")

    if not re.fullmatch(r"[A-Z0-9]{1,16}", symbol):
        raise CoinBakeryError("Invalid coin symbol.")

    if len(description.encode("utf-8")) > 1024:
        raise CoinBakeryError("Description is too long.")

    if not re.fullmatch(r"0x[0-9a-f]{64}", recipient):
        raise CoinBakeryError("Invalid Sui receiving address.")

    if int(recipient, 16) == 0:
        raise CoinBakeryError("Invalid Sui receiving address.")

    product = VendingProduct.objects.filter(
        product_key=PRODUCT_KEY,
        fulfillment_type=SERVICE_KEY,
        price_usd=PRICE_USD,
        is_active=True,
    ).first()

    if product is None:
        raise CoinBakeryError("Coin creation product unavailable.")

    data, digest = normalize_artwork(artwork)
    order_id = uuid.uuid4()
    stored_image = None
    storage = None

    try:
        with transaction.atomic():
            asset = EconomyAsset.objects.create(
                founder_account=None,
                name=name,
                symbol=symbol,
                chain="sui",
                decimals=DECIMALS,
                genesis_supply_base_units=SUPPLY_BASE_UNITS,
                status=EconomyAsset.STATUS_DRAFT,
                metadata={
                    "issuance_source": "bakery",
                    "issuance_policy": POLICY,
                    "bakery_order_id": str(order_id),
                    "module_name": f"coin_{order_id.hex}",
                    "coin_struct_name": f"COIN_{order_id.hex.upper()}",
                    "publication_key": f"bakery-{order_id.hex}",
                    "network": "mainnet",
                },
            )

            order = CoinBakeryOrder(
                id=order_id,
                buyer=buyer,
                asset=asset,
                description=description,
                recipient_address=recipient,
                image_sha256=digest,
                price_usd=PRICE_USD,
            )

            order.image.save(
                f"{order_id.hex}/{digest}.png",
                ContentFile(data),
                save=False,
            )

            stored_image = order.image.name
            storage = order.image.storage

            order.image_url = public_artwork_url(order.image)
            order.binding_sha256 = order_binding(order)
            order.save(force_insert=True)

            intent = create_vending_payment_intent(
                product=product,
                buyer=buyer,
                purpose="platform_service",
                payment_method=method,
                amount_usd=PRICE_USD,
                metadata={
                    "service": SERVICE_KEY,
                    "bakery_order_id": str(order.pk),
                    "binding_sha256": order.binding_sha256,
                },
            )

            order.payment_intent = intent
            order.save(update_fields=["payment_intent", "updated_at"])

            return order

    except Exception as exc:
        if stored_image and storage:
            storage.delete(stored_image)

        if isinstance(exc, IntegrityError):
            raise CoinBakeryError(
                "Coin name or symbol is already reserved."
            ) from exc

        raise


def bind_settled_bakery_order(intent):
    """
    Record the paid obligation, leaving PaymentIntent settled until
    the separate publication workflow proves actual delivery.
    """
    with transaction.atomic():
        order = (
            CoinBakeryOrder.objects
            .select_for_update()
            .get(payment_intent_id=intent.pk)
        )

        asset = order.asset
        metadata = intent.metadata or {}
        method = metadata.get("payment_method")

        valid = (
            intent.status == "settled"
            and intent.paid_at is not None
            and intent.user_id == order.buyer_id
            and intent.purpose == "platform_service"
            and intent.amount == PRICE_USD
            and intent.currency == "USD"
            and intent.vending_product is not None
            and intent.vending_product.product_key == PRODUCT_KEY
            and intent.vending_product.fulfillment_type == SERVICE_KEY
            and method in EXTERNAL_PAY_METHODS
            and intent.settlement_source
                == SETTLEMENT_SOURCE_BY_PAYMENT_METHOD[method]
            and (
                valid_bakery_sui_receipt(order, intent)
                if method == "sui"
                else bool(intent.btcpay_invoice_id)
            )
            and metadata.get("service") == SERVICE_KEY
            and metadata.get("bakery_order_id") == str(order.pk)
            and metadata.get("binding_sha256") == order.binding_sha256
            and order.binding_sha256 == order_binding(order)
            and asset.founder_account_id is None
            and asset.chain == "sui"
            and asset.decimals == DECIMALS
            and asset.genesis_supply_base_units == SUPPLY_BASE_UNITS
            and asset.metadata.get("issuance_policy") == POLICY
        )

        if not valid:
            raise CoinBakeryError("Coin creation payment binding mismatch.")

        if order.status == CoinBakeryOrder.STATUS_AWAITING:
            order.status = CoinBakeryOrder.STATUS_PAID
            order.paid_at = intent.paid_at
            order.save(update_fields=["status", "paid_at", "updated_at"])

        # Publication and final fulfillment are deliberately separate.
        return False


def valid_bakery_sui_receipt(order, intent):
    proof = (intent.metadata or {}).get("bakery_sui_payment_proof")

    return bool(
        isinstance(proof, dict)
        and intent.settlement_reference
        and proof.get("order_id") == str(order.pk)
        and proof.get("intent_id") == str(intent.pk)
        and proof.get("binding_sha256") == order.binding_sha256
        and proof.get("tx_digest") == intent.settlement_reference
        and re.fullmatch(r"0x[0-9a-f]{64}$", str(
            proof.get("payer_address", "")
        ))
        and re.fullmatch(r"[0-9a-f]{64}", str(
            proof.get("message_sha256", "")
        ))
        and str(proof.get("checkpoint_timestamp_ms", "")).isdigit()
    )


def bakery_sui_proof_message(order, intent, digest, payer):
    metadata = intent.metadata or {}
    payload = {
        "order_id": str(order.pk),
        "intent_id": str(intent.pk),
        "binding_sha256": order.binding_sha256,
        "tx_digest": digest,
        "payer_address": payer,
        "recipient": metadata.get("sui_recipient_address"),
        "amount_mist": metadata.get("sui_required_mist"),
        "quoted_at": metadata.get("sui_quoted_at"),
        "expires_at": metadata.get("sui_quote_expires_at"),
        "attempt_started_at": (
            metadata.get("bakery_sui_attempt") or {}
        ).get("started_at"),
        "network": "mainnet",
    }

    return (
        "FANZ Coin Bakery payment proof v1" + chr(10)
        + json.dumps(payload, sort_keys=True, separators=(",", ":"))
    )


@transaction.atomic
def verify_bakery_sui_order(*, buyer, order_id, tx_digest,
                            payer_address, signature):
    from .sui_adapter import SuiAdapterError, verify_personal_message
    from .sui_payment_services import _settle_locked_sui_payment

    if not buyer.is_authenticated or not getattr(
        settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False
    ):
        raise CoinBakeryError("Bakery SUI verification is disabled.")

    digest = str(tx_digest or "").strip()
    payer = str(payer_address or "").strip().lower()

    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", digest):
        raise CoinBakeryError("Invalid SUI transaction digest.")

    if not re.fullmatch(r"0x[0-9a-f]{64}$", payer) or int(payer, 16) == 0:
        raise CoinBakeryError("Invalid paying wallet.")

    if not isinstance(signature, str) or not 1 <= len(signature) <= 16384:
        raise CoinBakeryError("Wallet signature required.")

    intent_id = CoinBakeryOrder.objects.filter(
        pk=order_id, buyer=buyer
    ).values_list("payment_intent_id", flat=True).first()

    if intent_id is None:
        raise CoinBakeryError("Coin order not found.")

    intent = PaymentIntent.objects.select_for_update().get(pk=intent_id)
    order = CoinBakeryOrder.objects.select_for_update().get(
        pk=order_id, buyer=buyer, payment_intent=intent
    )

    metadata = intent.metadata or {}

    if not (
        order.status in {
            CoinBakeryOrder.STATUS_AWAITING,
            CoinBakeryOrder.STATUS_PAID,
        }
        and intent.user_id == buyer.pk
        and intent.purpose == "platform_service"
        and intent.amount == order.price_usd == PRICE_USD
        and intent.currency == "USD"
        and intent.settlement_source == PaymentIntent.SETTLEMENT_SUI
        and intent.vending_product is not None
        and intent.vending_product.product_key == PRODUCT_KEY
        and intent.vending_product.fulfillment_type == SERVICE_KEY
        and metadata.get("payment_method") == "sui"
        and metadata.get("service") == SERVICE_KEY
        and metadata.get("bakery_order_id") == str(order.pk)
        and metadata.get("binding_sha256") == order.binding_sha256
        and order.binding_sha256 == order_binding(order)
    ):
        raise CoinBakeryError("Coin creation payment binding mismatch.")

    attempt = metadata.get("bakery_sui_attempt")
    if (
        not isinstance(attempt, dict)
        or attempt.get("payer_address") != payer
        or not attempt.get("started_at")
    ):
        raise CoinBakeryError("No matching SUI payment attempt.")

    message = bakery_sui_proof_message(order, intent, digest, payer)

    try:
        result = verify_personal_message(
            message=message,
            signature=signature,
            expected_address=payer,
        )
    except SuiAdapterError as exc:
        raise CoinBakeryError("Wallet signature verification failed.") from exc

    if (
        not isinstance(result, dict)
        or result.get("valid") is not True
        or result.get("signer_address") != payer
    ):
        raise CoinBakeryError("Wallet signature verification failed.")

    proof = {
        "order_id": str(order.pk),
        "intent_id": str(intent.pk),
        "binding_sha256": order.binding_sha256,
        "tx_digest": digest,
        "payer_address": payer,
        "message_sha256": hashlib.sha256(message.encode()).hexdigest(),
        "attempt_started_at": attempt["started_at"],
    }

    intent, changed = _settle_locked_sui_payment(
        intent,
        tx_digest=digest,
        recipient_address=metadata.get("sui_recipient_address"),
        minimum_amount_mist=metadata.get("sui_required_mist"),
        bakery_proof=proof,
    )

    if intent.status == "settled":
        bind_settled_bakery_order(intent)

    return intent, changed


@transaction.atomic
def begin_bakery_sui_attempt(*, buyer, order_id, payer_address,
                             expected_recipient=None, expected_amount=None):
    from django.utils import timezone
    from .sui_quote_services import _parse_quote_datetime, SuiPaymentQuoteError

    if not buyer.is_authenticated or not getattr(
        settings, "COIN_BAKERY_SUI_CHECKOUT_ENABLED", False
    ):
        raise CoinBakeryError("Bakery SUI checkout is disabled.")

    payer = str(payer_address or "").strip().lower()

    if not re.fullmatch(r"0x[0-9a-f]{64}$", payer) or int(payer, 16) == 0:
        raise CoinBakeryError("Invalid paying wallet.")

    intent_id = CoinBakeryOrder.objects.filter(
        pk=order_id, buyer=buyer
    ).values_list("payment_intent_id", flat=True).first()

    if intent_id is None:
        raise CoinBakeryError("Coin order not found.")

    intent = PaymentIntent.objects.select_for_update().get(pk=intent_id)
    order = CoinBakeryOrder.objects.select_for_update().get(
        pk=order_id, buyer=buyer, payment_intent=intent
    )
    metadata = dict(intent.metadata or {})

    if not (
        order.status == CoinBakeryOrder.STATUS_AWAITING
        and intent.status in {"created", "invoice_created"}
        and intent.user_id == buyer.pk
        and intent.purpose == "platform_service"
        and intent.amount == order.price_usd == PRICE_USD
        and intent.currency == "USD"
        and intent.settlement_source == PaymentIntent.SETTLEMENT_SUI
        and intent.vending_product is not None
        and intent.vending_product.product_key == PRODUCT_KEY
        and intent.vending_product.fulfillment_type == SERVICE_KEY
        and metadata.get("service") == SERVICE_KEY
        and metadata.get("payment_method") == "sui"
        and metadata.get("bakery_order_id") == str(order.pk)
        and metadata.get("binding_sha256") == order.binding_sha256
        and order.binding_sha256 == order_binding(order)
    ):
        raise CoinBakeryError("Invalid Bakery checkout.")

    if "bakery_sui_attempt" in metadata:
        raise CoinBakeryError(
            "A payment attempt already exists. Verify the existing transaction."
        )

    try:
        quoted = _parse_quote_datetime(metadata["sui_quoted_at"])
        expires = _parse_quote_datetime(metadata["sui_quote_expires_at"])
        amount = int(metadata["sui_required_mist"])
        recipient = metadata["sui_recipient_address"]
    except (KeyError, TypeError, ValueError, SuiPaymentQuoteError) as exc:
        raise CoinBakeryError("Prepare a valid SUI quote first.") from exc

    now = timezone.now()

    if not (
        quoted <= now < expires
        and amount > 0
        and isinstance(recipient, str)
        and re.fullmatch(r"0x[0-9a-f]{64}$", recipient)
        and int(recipient, 16) != 0
        and recipient != payer
    ):
        raise CoinBakeryError("Invalid or expired SUI payment quote.")

    if (
        expected_recipient is not None
        and expected_recipient != recipient
    ) or (
        expected_amount is not None
        and expected_amount != str(amount)
    ):
        raise CoinBakeryError("Payment quote changed. Reload the order.")

    metadata["bakery_sui_attempt"] = {
        "payer_address": payer,
        "started_at": now.isoformat(),
    }

    intent.metadata = metadata
    intent.save(update_fields=["metadata", "updated_at"])

    return {
        "order_id": str(order.pk),
        "payment_intent_id": intent.pk,
        "recipient_address": recipient,
        "amount_mist": str(amount),
        "payer_address": payer,
        "expires_at": expires.isoformat(),
    }


def store_rebrand_artwork(asset, upload):
    """Save independent, content-addressed coin artwork."""
    from types import SimpleNamespace
    from django.core.files.storage import default_storage

    data, digest = normalize_artwork(upload)

    name = f"coin_bakery/rebrands/{asset.pk}/{digest}.png"

    if default_storage.exists(name):
        with default_storage.open(name, "rb") as existing:
            if hashlib.sha256(existing.read()).hexdigest() != digest:
                raise CoinBakeryError("Stored artwork checksum mismatch.")
    else:
        name = default_storage.save(name, ContentFile(data))

    return public_artwork_url(
        SimpleNamespace(url=default_storage.url(name))
    )
