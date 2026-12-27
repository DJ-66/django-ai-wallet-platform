import base64
import binascii
import hashlib
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import (
    BidWallet,
    EconomyAsset,
    FounderAccount,
    PaymentIntent,
    WalletTransaction,
)
from .utils import SYSTEM_WALLET_USERNAME, get_system_wallet


REBRAND_CREDITS = 100
REBRAND_USD = Decimal("5.00")
SERVICE_KEY = "founder_coin_rebrand"
PENDING_REBRAND_KEY = "coin_rebrand_pending_v1"
VERIFIED_REBRAND_KEY = "coin_rebrand_verified_v1"


class CoinRebrandPaymentError(Exception):
    pass


def bakery_rebrand_order(asset, user):
    from django.conf import settings
    from .models import CoinBakeryOrder

    if not (
        getattr(settings, "COIN_BAKERY_REBRAND_ENABLED", False)
        and asset.founder_account_id is None
        and (asset.metadata or {}).get("issuance_source") == "bakery"
        and asset.status == EconomyAsset.STATUS_ACTIVE
        and asset.supply_fixed_at
        and asset.coin_type
    ):
        raise CoinRebrandPaymentError("Standalone coin rebrand is unavailable.")

    order = CoinBakeryOrder.objects.filter(
        asset=asset,
        buyer=user,
        status=CoinBakeryOrder.STATUS_PUBLISHED,
    ).first()

    if order is None:
        raise CoinRebrandPaymentError("This coin is not in your Bakery orders.")

    return order


def validate_coin_rebrand_request(
    *,
    user,
    asset_id,
    publication_key,
    icon_url,
    lock_asset=False,
):
    """
    Validate and normalize one exact Coin Rebrand
    request without charging any payment rail.

    Returns:
        (asset, publication_key, icon_url)
    """
    queryset = (
        EconomyAsset.objects
        .select_related("founder_account")
    )

    if lock_asset:
        queryset = queryset.select_for_update(of=("self",))

    try:
        asset = queryset.get(pk=asset_id)
    except (EconomyAsset.DoesNotExist, TypeError, ValueError, OverflowError) as exc:
        raise CoinRebrandPaymentError("Founder coin was not found.") from exc

    founder = asset.founder_account

    if founder is None:
        bakery_rebrand_order(asset, user)

    elif founder.owner_root_id != user.pk:
        raise CoinRebrandPaymentError(
            "You do not currently own this "
            "Founder property."
        )

    if asset.status != EconomyAsset.STATUS_ACTIVE:
        raise CoinRebrandPaymentError(
            "Founder coin is not active."
        )

    if asset.chain != "sui":
        raise CoinRebrandPaymentError(
            "Founder coin is not a Sui asset."
        )

    expected_publication_key = str(
        (asset.metadata or {}).get(
            "publication_key",
            "",
        )
    ).strip()

    if (
        not expected_publication_key
        or expected_publication_key
        != str(publication_key).strip()
    ):
        raise CoinRebrandPaymentError(
            "Founder coin publication "
            "does not match."
        )

    normalized_icon_url = str(
        icon_url or ""
    ).strip()

    if not normalized_icon_url:
        raise CoinRebrandPaymentError(
            "Coin image URL is required."
        )

    return (
        asset,
        expected_publication_key,
        normalized_icon_url,
    )


def bind_paid_coin_rebrand_entitlement(
    *,
    payment_intent,
):
    """
    Bind one already-paid PaymentIntent to an exact
    Coin Rebrand entitlement.

    This does not charge any payment rail and does not
    execute the Sui rebrand transaction.
    """
    if not isinstance(
        payment_intent,
        PaymentIntent,
    ):
        raise TypeError(
            "payment_intent must be a PaymentIntent"
        )

    if payment_intent.user_id is None:
        raise CoinRebrandPaymentError(
            "Coin Rebrand payment has no user."
        )

    metadata = dict(
        payment_intent.metadata or {}
    )

    try:
        asset_id = int(
            metadata["asset_id"]
        )
        publication_key = str(
            metadata["publication_key"]
        ).strip()
        icon_url = str(
            metadata["icon_url"]
        ).strip()
    except (
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        raise CoinRebrandPaymentError(
            "Coin Rebrand payment has invalid metadata."
        ) from exc

    (
        asset,
        expected_publication_key,
        normalized_icon_url,
    ) = validate_coin_rebrand_request(
        user=payment_intent.user,
        asset_id=asset_id,
        publication_key=publication_key,
        icon_url=icon_url,
        lock_asset=False,
    )

    if asset.founder_account_id is None and (
        payment_intent.settlement_source != PaymentIntent.SETTLEMENT_BTCPAY
        or metadata.get("payment_method") not in ("btc", "doge")
        or payment_intent.amount != REBRAND_USD
        or payment_intent.currency != "USD"
        or not payment_intent.btcpay_invoice_id
    ):
        raise CoinRebrandPaymentError(
            "Standalone coin rebrand payment evidence is invalid."
        )

    metadata.update({
        "service": SERVICE_KEY,
        "asset_id": asset.pk,
        "publication_key":
            expected_publication_key,
        "icon_url":
            normalized_icon_url,
        "owner_root_id":
            payment_intent.user_id,
    })

    payment_intent.metadata = metadata
    payment_intent.save(
        update_fields=[
            "metadata",
            "updated_at",
        ]
    )

    return payment_intent


def prepare_coin_rebrand_transaction(
    *,
    publication_key,
    icon_url,
    expected_image_action,
):
    """
    Prepare the owner-signed Sui Coin Image transaction.

    Payment/entitlement must already have been handled by
    the caller when expected_image_action == "rebrand".

    This function does not charge any payment rail.
    """
    from .sui_adapter import (
        SuiAdapterError,
        prepare_creator_coin_image_rebrand,
    )

    response = prepare_creator_coin_image_rebrand(
        publication_key,
        icon_url=icon_url,
    )

    prepared = response.get("prepared")

    if not isinstance(prepared, dict):
        raise SuiAdapterError(
            "Sui service returned no prepared "
            "Coin Image transaction."
        )

    prepared_action = str(
        prepared.get(
            "image_action",
            "",
        )
    ).strip().lower()

    if prepared_action != expected_image_action:
        raise SuiAdapterError(
            "Coin Image state changed while "
            "preparing the transaction. "
            "Please try again."
        )

    return prepared


def _get_fulfilled_coin_rebrand_payment(
    *,
    user,
    payment_intent_id,
    allow_legacy_credits=False,
    lock=False,
    allow_verified=False,
):
    """Resolve exactly one fulfilled, owner-scoped rebrand entitlement."""
    queryset = PaymentIntent.objects.select_related("vending_product")
    if lock:
        queryset = queryset.select_for_update(of=("self",))
    try:
        intent = queryset.get(
            pk=payment_intent_id,
            user=user,
            purpose="platform_service",
            status="fulfilled",
            amount=REBRAND_USD,
            currency="USD",
            metadata__service=SERVICE_KEY,
            metadata__owner_root_id=user.pk,
        )
    except (PaymentIntent.DoesNotExist, TypeError, ValueError, OverflowError) as exc:
        raise CoinRebrandPaymentError(
            "Paid Coin Rebrand entitlement was not found."
        ) from exc

    metadata = intent.metadata or {}
    method = metadata.get("payment_method")
    product = intent.vending_product
    external = (
        product is not None
        and product.product_key == "founder-coin-rebrand"
        and product.fulfillment_type == "coin_rebrand"
        and (
            (method in ("btc", "doge")
             and intent.settlement_source == PaymentIntent.SETTLEMENT_BTCPAY
             and bool(intent.btcpay_invoice_id))
            or (method == "sui"
                and intent.settlement_source == PaymentIntent.SETTLEMENT_SUI
                and bool(intent.settlement_reference))
        )
    )
    legacy = False
    if (
        allow_legacy_credits
        and product is None
        and method == "credits"
        and intent.settlement_source == PaymentIntent.SETTLEMENT_INTERNAL
        and metadata.get("credits_charged") == REBRAND_CREDITS
    ):
        wallet_id = metadata.get("wallet_transaction_id")
        legacy = (
            type(wallet_id) is int
            and wallet_id > 0
            and intent.settlement_reference == f"wallet-transaction:{wallet_id}"
            and WalletTransaction.objects.filter(
                pk=wallet_id,
                sender__user=user,
                receiver__user__username=SYSTEM_WALLET_USERNAME,
                amount=REBRAND_CREDITS,
                transaction_type="purchase",
            ).exclude(receiver__user=user).exists()
        )
    if not (external or legacy):
        raise CoinRebrandPaymentError("Coin Rebrand payment evidence does not match.")
    if VERIFIED_REBRAND_KEY in metadata and not allow_verified:
        raise CoinRebrandPaymentError("This Coin Rebrand entitlement has already been used.")

    try:
        asset_id = int(
            metadata["asset_id"]
        )
        publication_key = str(
            metadata["publication_key"]
        ).strip()
        icon_url = str(
            metadata["icon_url"]
        ).strip()
    except (
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        raise CoinRebrandPaymentError(
            "Paid Coin Rebrand entitlement "
            "has invalid metadata."
        ) from exc

    if EconomyAsset.objects.filter(
        pk=asset_id, founder_account__isnull=True,
    ).exists() and not (
        method in ("btc", "doge")
        and intent.settlement_source == PaymentIntent.SETTLEMENT_BTCPAY
    ):
        raise CoinRebrandPaymentError(
            "Unsupported standalone coin rebrand settlement."
        )

    return intent, asset_id, publication_key, icon_url


def get_paid_coin_rebrand_entitlement(
    *,
    user,
    payment_intent_id,
    allow_legacy_credits=False,
    lock=False,
    allow_verified=False,
):
    """Resolve a paid entitlement and require current asset ownership."""
    intent, asset_id, publication_key, icon_url = (
        _get_fulfilled_coin_rebrand_payment(
            user=user,
            payment_intent_id=payment_intent_id,
            allow_legacy_credits=allow_legacy_credits,
            lock=lock,
            allow_verified=allow_verified,
        )
    )

    asset, publication_key, icon_url = validate_coin_rebrand_request(
        user=user,
        asset_id=asset_id,
        publication_key=publication_key,
        icon_url=icon_url,
        lock_asset=False,
    )

    return intent, asset, publication_key, icon_url


def prepared_coin_rebrand_digest(encoded):
    """Sui TransactionData digest: Base58(Blake2b-256(type tag + BCS))."""
    if not isinstance(encoded, str) or not encoded or len(encoded) > 1048576:
        raise CoinRebrandPaymentError("Invalid prepared Coin Image transaction.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise CoinRebrandPaymentError("Invalid prepared Coin Image transaction.") from exc
    if not raw:
        raise CoinRebrandPaymentError("Empty prepared Coin Image transaction.")
    digest = hashlib.blake2b(b"TransactionData::" + raw, digest_size=32).digest()
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = int.from_bytes(digest, "big")
    digits = []
    while number:
        number, remainder = divmod(number, 58)
        digits.append(alphabet[remainder])
    return "1" * (len(digest) - len(digest.lstrip(b"\x00"))) + "".join(reversed(digits))


def _lock_rebrand_asset(user, asset_id):
    """Serialize image operations with Founder ownership changes."""
    try:
        founder_id = EconomyAsset.objects.values_list(
            "founder_account_id", flat=True
        ).get(pk=asset_id)
        if founder_id is None:
            asset = EconomyAsset.objects.select_for_update().get(
                pk=asset_id,
                status=EconomyAsset.STATUS_ACTIVE,
                chain="sui",
            )
            bakery_rebrand_order(asset, user)

            key = str((asset.metadata or {}).get("publication_key", ""))
            if not key:
                raise CoinRebrandPaymentError("Coin publication is unavailable.")

            return asset, key

        founder = FounderAccount.objects.select_for_update().get(
            pk=founder_id, owner_root=user
        )
        asset = EconomyAsset.objects.select_for_update(of=("self",)).get(
            pk=asset_id, founder_account=founder,
            status=EconomyAsset.STATUS_ACTIVE, chain="sui"
        )
    except (EconomyAsset.DoesNotExist, FounderAccount.DoesNotExist,
            TypeError, ValueError, OverflowError) as exc:
        raise CoinRebrandPaymentError("Owned active Founder coin was not found.") from exc
    publication_key = str((asset.metadata or {}).get("publication_key", "")).strip()
    if not asset.coin_type or not publication_key:
        raise CoinRebrandPaymentError("Founder coin publication is unavailable.")
    return asset, publication_key


def _rebrand_binding(user, asset, publication_key, icon_url, action, intent_id):
    return {
        "owner_root_id": user.pk,
        "asset_id": asset.pk,
        "coin_type": asset.coin_type,
        "publication_key": publication_key,
        "icon_url": icon_url,
        "image_action": action,
        "payment_intent_id": intent_id,
    }


def _binding_matches(record, binding):
    return isinstance(record, dict) and all(
        key in record and record[key] == value for key, value in binding.items()
    )


def _rebrand_intent_id(value):
    if value is None or value == "":
        return None
    try:
        value = int(value)
        if not 0 < value <= 2**63 - 1:
            raise ValueError()
    except (TypeError, ValueError, OverflowError) as exc:
        raise CoinRebrandPaymentError("Invalid Coin Rebrand payment intent.") from exc
    return value


def _bound_rebrand_payment(user, asset, publication_key, icon_url, action,
                           intent_id, *, allow_verified=False):
    if asset.founder_account_id is None:
        bakery_rebrand_order(asset, user)
        if action != "rebrand":
            raise CoinRebrandPaymentError(
                "Bakery genesis branding is already included in the paid coin."
            )

    if action == "genesis" and intent_id is None:
        return None
    if action != "rebrand" or intent_id is None:
        raise CoinRebrandPaymentError("Coin Image action and payment do not match.")
    intent, paid_asset, paid_key, paid_icon = get_paid_coin_rebrand_entitlement(
        user=user, payment_intent_id=intent_id, allow_legacy_credits=True,
        lock=True, allow_verified=allow_verified,
    )
    if (paid_asset.pk, paid_key, paid_icon) != (asset.pk, publication_key, icon_url):
        raise CoinRebrandPaymentError("Coin Rebrand entitlement does not match this image.")
    if (
        asset.founder_account_id is None
        and intent.settlement_source == PaymentIntent.SETTLEMENT_INTERNAL
    ):
        raise CoinRebrandPaymentError(
            "Standalone rebrands require an external payment."
        )

    return intent


@transaction.atomic
def prepare_authorized_coin_rebrand(
    *, user, asset_id, publication_key, icon_url, expected_image_action,
    payment_intent_id=None,
):
    """Bind an exact server-prepared transaction before exposing it to the wallet."""
    asset, actual_key = _lock_rebrand_asset(user, asset_id)
    icon_url = str(icon_url or "").strip()
    if publication_key != actual_key or not icon_url:
        raise CoinRebrandPaymentError("Coin Image preparation does not match this asset.")
    intent_id = _rebrand_intent_id(payment_intent_id)
    _bound_rebrand_payment(
        user, asset, actual_key, icon_url, expected_image_action, intent_id
    )
    binding = _rebrand_binding(
        user, asset, actual_key, icon_url, expected_image_action, intent_id
    )
    metadata = dict(asset.metadata or {})
    if PENDING_REBRAND_KEY in metadata:
        pending = metadata[PENDING_REBRAND_KEY]
        if not _binding_matches(pending, binding):
            raise CoinRebrandPaymentError(
                "Another Coin Image transaction is pending. Resume it or request reconciliation."
            )
        prepared = pending.get("prepared")
        if (not isinstance(prepared, dict)
                or prepared_coin_rebrand_digest(prepared.get("transaction_bytes_b64"))
                    != pending.get("tx_digest")):
            raise CoinRebrandPaymentError("Pending Coin Image transaction requires reconciliation.")
        return prepared

    prepared = prepare_coin_rebrand_transaction(
        publication_key=actual_key, icon_url=icon_url,
        expected_image_action=expected_image_action,
    )
    if (
        prepared.get("publication_key") != actual_key
        or prepared.get("icon_url") != icon_url
        or not isinstance(prepared.get("owner_address"), str)
        or not prepared["owner_address"]
        or not isinstance(prepared.get("prepared_at"), str)
        or not prepared["prepared_at"]
        or str(prepared.get("price_usd")) != (
            "0.00" if expected_image_action == "genesis" else "5.00"
        )
    ):
        raise CoinRebrandPaymentError("Prepared Coin Image transaction does not match the request.")
    if asset.founder_account_id is None:
        order = bakery_rebrand_order(asset, user)
        if prepared["owner_address"].lower() != order.recipient_address:
            raise CoinRebrandPaymentError(
                "Metadata ownership has changed. Owner reconciliation is required."
            )

    digest = prepared_coin_rebrand_digest(prepared.get("transaction_bytes_b64"))
    if PaymentIntent.objects.filter(
        metadata__coin_rebrand_verified_v1__tx_digest=digest
    ).exists() or (
        isinstance(metadata.get(VERIFIED_REBRAND_KEY), dict)
        and metadata[VERIFIED_REBRAND_KEY].get("tx_digest") == digest
    ):
        raise CoinRebrandPaymentError("Prepared Coin Image transaction was already verified.")
    # Keep unsigned bytes, not wallet credentials. Never replace an outstanding
    # preparation: a wallet may already have broadcast it.
    saved = {key: prepared[key] for key in (
        "publication_key", "icon_url", "owner_address", "prepared_at",
        "price_usd", "image_action", "transaction_bytes_b64",
    )}
    metadata[PENDING_REBRAND_KEY] = {
        **binding, "tx_digest": digest, "prepared": saved,
    }
    asset.metadata = metadata
    asset.save(update_fields=["metadata", "updated_at"])
    return saved


@transaction.atomic
def verify_authorized_coin_rebrand(*, user, asset_id, payment_intent_id, tx_digest):
    """Check local authorization before any Sui verification request."""
    from .sui_adapter import verify_creator_coin_image_rebrand

    asset, publication_key = _lock_rebrand_asset(user, asset_id)
    intent_id = _rebrand_intent_id(payment_intent_id)
    metadata = dict(asset.metadata or {})
    pending = metadata.get(PENDING_REBRAND_KEY)

    # Exact successful retries are read-only. Paid receipts survive subsequent
    # image changes; genesis has no paid entitlement.
    if intent_id is not None:
        intent, paid_asset, paid_key, paid_icon = get_paid_coin_rebrand_entitlement(
            user=user, payment_intent_id=intent_id, allow_legacy_credits=True,
            lock=True, allow_verified=True,
        )
        if paid_asset.pk != asset.pk or paid_key != publication_key:
            raise CoinRebrandPaymentError("Coin Rebrand entitlement does not match this asset.")
        receipt = (intent.metadata or {}).get(VERIFIED_REBRAND_KEY)
        if VERIFIED_REBRAND_KEY in (intent.metadata or {}):
            expected = _rebrand_binding(
                user, asset, publication_key, paid_icon, "rebrand", intent_id
            )
            if tx_digest and _binding_matches(receipt, {**expected, "tx_digest": tx_digest}):
                return asset, receipt
            raise CoinRebrandPaymentError("This Coin Rebrand entitlement has already been used.")
    else:
        receipt = metadata.get(VERIFIED_REBRAND_KEY)
        if isinstance(receipt, dict) and tx_digest and _binding_matches(receipt, {
            **_rebrand_binding(user, asset, publication_key, receipt.get("icon_url"),
                               "genesis", None),
            "tx_digest": tx_digest,
        }):
            return asset, receipt

    if not isinstance(pending, dict):
        raise CoinRebrandPaymentError("No authorized Coin Image transaction is pending.")
    icon_url = pending.get("icon_url")
    action = pending.get("image_action")
    binding = _rebrand_binding(user, asset, publication_key, icon_url, action, intent_id)
    prepared = pending.get("prepared")
    if (
        not icon_url
        or not _binding_matches(pending, binding)
        or not isinstance(prepared, dict)
        or prepared.get("publication_key") != publication_key
        or prepared.get("icon_url") != icon_url
        or prepared.get("image_action") != action
        or not tx_digest
        or pending.get("tx_digest") != tx_digest
        or prepared_coin_rebrand_digest(prepared.get("transaction_bytes_b64")) != tx_digest
    ):
        raise CoinRebrandPaymentError("Coin Image transaction does not match the authorized preparation.")

    intent = _bound_rebrand_payment(
        user, asset, publication_key, icon_url, action, intent_id
    )
    if PaymentIntent.objects.filter(
        metadata__coin_rebrand_verified_v1__tx_digest=tx_digest
    ).exists() or (
        isinstance(metadata.get(VERIFIED_REBRAND_KEY), dict)
        and metadata[VERIFIED_REBRAND_KEY].get("tx_digest") == tx_digest
    ):
        raise CoinRebrandPaymentError("Coin Image transaction has already been verified.")

    response = verify_creator_coin_image_rebrand(publication_key, tx_digest=tx_digest)
    verification = response.get("verification") if isinstance(response, dict) else None
    if not _binding_matches(verification, {
        "publication_key": publication_key,
        "tx_digest": tx_digest,
        "icon_url": icon_url,
        "image_action": action,
        "price_usd": "0.00" if action == "genesis" else "5.00",
        "changed": True,
    }):
        # Do not consume a paid obligation or start a replacement transaction
        # after an inconclusive provider response or a cross-system failure.
        raise CoinRebrandPaymentError("Coin Image verification requires reconciliation.")

    receipt = {**binding, "tx_digest": tx_digest, "verified_at": timezone.now().isoformat()}
    if intent is not None:
        intent.metadata = {**intent.metadata, VERIFIED_REBRAND_KEY: receipt}
        intent.save(update_fields=["metadata", "updated_at"])
    metadata[VERIFIED_REBRAND_KEY] = receipt
    del metadata[PENDING_REBRAND_KEY]
    asset.metadata = metadata
    asset.save(update_fields=["metadata", "updated_at"])
    return asset, receipt




def reconcile_pending_coin_image(*, user, asset_id, tx_digest=""):
    """
    Reconcile only the exact durable image preparation.

    A current owner may reconcile a former owner's already-authorized
    transaction. Payment ownership is never transferred. Unknown or failed
    outcomes remain pending; there is no discard or replacement operation.
    """
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from .sui_adapter import (
        get_creator_coin_image_status,
        verify_creator_coin_image_rebrand,
    )

    supplied_digest = str(tx_digest or "").strip()

    with transaction.atomic():
        asset, publication_key = _lock_rebrand_asset(user, asset_id)
        metadata = dict(asset.metadata or {})
        pending = metadata.get(PENDING_REBRAND_KEY)

        if pending is None:
            receipt = metadata.get(VERIFIED_REBRAND_KEY)

            if supplied_digest and _binding_matches(receipt, {
                "owner_root_id": user.pk,
                "asset_id": asset.pk,
                "coin_type": asset.coin_type,
                "publication_key": publication_key,
                "tx_digest": supplied_digest,
            }):
                return asset, receipt

            if (
                not supplied_digest
                and isinstance(receipt, dict)
                and receipt.get("tx_digest")
                and receipt.get("owner_root_id")
                and receipt.get("owner_root_id") != user.pk
                and _binding_matches(receipt, {
                    "digest_free_reconciler_id": user.pk,
                    "asset_id": asset.pk,
                    "coin_type": asset.coin_type,
                    "publication_key": publication_key,
                })
            ):
                return asset, receipt

            raise CoinRebrandPaymentError(
                "No Coin Image transaction is awaiting reconciliation."
            )

        if not isinstance(pending, dict):
            raise CoinRebrandPaymentError(
                "Pending Coin Image transaction requires reconciliation."
            )

        original_owner_id = pending.get("owner_root_id")
        intent_id = pending.get("payment_intent_id")
        icon_url = pending.get("icon_url")
        action = pending.get("image_action")
        prepared = pending.get("prepared")
        digest = pending.get("tx_digest")

        if (
            type(original_owner_id) is not int
            or original_owner_id <= 0
            or not isinstance(icon_url, str)
            or not icon_url
            or action not in ("genesis", "rebrand")
            or not isinstance(digest, str)
            or not digest
        ):
            raise CoinRebrandPaymentError(
                "Pending Coin Image authorization is invalid."
            )

        if (
            original_owner_id == user.pk
            and supplied_digest != digest
        ) or (
            supplied_digest and supplied_digest != digest
        ):
            raise CoinRebrandPaymentError(
                "Digest does not match the pending Coin Image transaction."
            )

        binding = {
            "owner_root_id": original_owner_id,
            "asset_id": asset.pk,
            "coin_type": asset.coin_type,
            "publication_key": publication_key,
            "icon_url": icon_url,
            "image_action": action,
            "payment_intent_id": intent_id,
        }

        expected_price = "0.00" if action == "genesis" else "5.00"

        if (
            not _binding_matches(pending, binding)
            or not _binding_matches(prepared, {
                "publication_key": publication_key,
                "icon_url": icon_url,
                "image_action": action,
                "price_usd": expected_price,
            })
            or not isinstance(prepared.get("owner_address"), str)
            or not prepared["owner_address"]
            or not isinstance(prepared.get("prepared_at"), str)
            or not prepared["prepared_at"]
            or prepared_coin_rebrand_digest(
                prepared.get("transaction_bytes_b64")
            ) != digest
        ):
            raise CoinRebrandPaymentError(
                "Pending Coin Image transaction binding is invalid."
            )

        intent = None

        if action == "genesis":
            if intent_id is not None:
                raise CoinRebrandPaymentError(
                    "Genesis preparation must not consume a paid entitlement."
                )
        else:
            if type(intent_id) is not int or intent_id <= 0:
                raise CoinRebrandPaymentError(
                    "Pending paid entitlement is invalid."
                )

            original_owner = get_user_model().objects.filter(
                pk=original_owner_id
            ).first()

            if original_owner is None:
                raise CoinRebrandPaymentError(
                    "Original purchaser requires FANZ support."
                )

            intent, paid_asset_id, paid_key, paid_icon = (
                _get_fulfilled_coin_rebrand_payment(
                    user=original_owner,
                    payment_intent_id=intent_id,
                    allow_legacy_credits=True,
                    lock=True,
                )
            )

            if (paid_asset_id, paid_key, paid_icon) != (
                asset.pk, publication_key, icon_url
            ):
                raise CoinRebrandPaymentError(
                    "Original paid entitlement does not match this preparation."
                )

        if PaymentIntent.objects.filter(
            metadata__coin_rebrand_verified_v1__tx_digest=digest
        ).exists() or (
            isinstance(metadata.get(VERIFIED_REBRAND_KEY), dict)
            and metadata[VERIFIED_REBRAND_KEY].get("tx_digest") == digest
        ):
            raise CoinRebrandPaymentError(
                "Coin Image transaction was already verified."
            )

        # All local authorization checks precede provider requests.
        response = get_creator_coin_image_status(publication_key)
        journal = response.get("coin_image") if isinstance(response, dict) else None

        if not _binding_matches(journal, {
            "publication_key": publication_key,
            "coin_type": asset.coin_type,
        }):
            raise CoinRebrandPaymentError(
                "Coin Image provider journal identity could not be established."
            )

        count = journal.get("coin_image_change_count")

        if type(count) is not int or count < 0:
            raise CoinRebrandPaymentError(
                "Coin Image provider journal is inconclusive."
            )

        if journal.get("coin_image_tx_digest") == digest:
            if (
                not _binding_matches(journal, {
                    "coin_image_url": icon_url,
                    "genesis_image_complete": True,
                })
                or not isinstance(journal.get("coin_image_set_at"), str)
                or not journal["coin_image_set_at"]
                or (action == "genesis" and count != 0)
                or (action == "rebrand" and count < 1)
            ):
                raise CoinRebrandPaymentError(
                    "Confirmed journal does not match the authorized image."
                )

            reconciliation_source = "provider_journal"

        else:
            # Verify the exact existing digest. No preparation or broadcast.
            response = verify_creator_coin_image_rebrand(
                publication_key, tx_digest=digest
            )

            verification = (
                response.get("verification")
                if isinstance(response, dict) else None
            )

            if not _binding_matches(verification, {
                "publication_key": publication_key,
                "tx_digest": digest,
                "icon_url": icon_url,
                "image_action": action,
                "price_usd": expected_price,
                "changed": True,
            }):
                raise CoinRebrandPaymentError(
                    "Coin Image outcome is unresolved. "
                    "The original preparation remains pending."
                )

            reconciliation_source = "provider_verification"

        receipt = {
            **binding,
            "tx_digest": digest,
            "verified_at": timezone.now().isoformat(),
            "reconciled_via": reconciliation_source,
        }

        if not supplied_digest and original_owner_id != user.pk:
            receipt["digest_free_reconciler_id"] = user.pk

        if intent is not None:
            intent.metadata = {
                **intent.metadata,
                VERIFIED_REBRAND_KEY: receipt,
            }
            intent.save(update_fields=["metadata", "updated_at"])

        metadata[VERIFIED_REBRAND_KEY] = receipt
        del metadata[PENDING_REBRAND_KEY]

        asset.metadata = metadata
        asset.save(update_fields=["metadata", "updated_at"])

        return asset, receipt


SUI_RECOVERY_CLAIM_LIMIT = 3
SUI_RECOVERY_CLAIM_STATUSES = (
    "created", "invoice_created", "processing", "expired",
)


def coin_rebrand_sui_recovery_queryset(user):
    """Original purchaser's SUI rebrand obligations only."""
    from django.db.models import Q
    from .models import PaymentIntent

    return PaymentIntent.objects.filter(
        user=user,
        purpose="platform_service",
        settlement_source=PaymentIntent.SETTLEMENT_SUI,
        vending_product__product_key="founder-coin-rebrand",
        vending_product__fulfillment_type="coin_rebrand",
        metadata__service="founder_coin_rebrand",
        metadata__payment_method="sui",
    ).filter(
        Q(metadata__owner_root_id=user.pk)
        | Q(metadata__owner_root_id=str(user.pk))
    )


def historical_coin_rebrand_sui_recovery_queryset(user):
    """Discover purchaser-scoped historical claims without changing payments."""
    return coin_rebrand_sui_recovery_queryset(user).filter(
        status__in=SUI_RECOVERY_CLAIM_STATUSES
    )


def _validate_sui_recovery_digest(value):
    """Validate syntax only; never infer payment from a digest."""
    digest = str(value or "").strip()
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

    if not 32 <= len(digest) <= 44:
        raise CoinRebrandPaymentError(
            "Enter a valid SUI transaction digest."
        )

    number = 0
    for character in digest:
        if character not in alphabet:
            raise CoinRebrandPaymentError(
                "Enter a valid SUI transaction digest."
            )
        number = number * 58 + alphabet.index(character)

    leading_zeroes = len(digest) - len(digest.lstrip("1"))
    decoded_size = leading_zeroes + (number.bit_length() + 7) // 8

    if decoded_size != 32:
        raise CoinRebrandPaymentError(
            "Enter a valid SUI transaction digest."
        )

    return digest


def record_coin_rebrand_sui_recovery_claim(
    *, user, payment_intent_id, tx_digest
):
    """
    Record an unverified historical payment claim.

    This does not contact a provider, settle or fulfill a payment,
    create an entitlement, or alter wallet balances.
    """
    from django.db import transaction
    from django.utils import timezone
    from .models import PaymentIntent

    digest = _validate_sui_recovery_digest(tx_digest)

    with transaction.atomic():
        try:
            intent = (
                coin_rebrand_sui_recovery_queryset(user)
                .select_for_update(of=("self",))
                .get(pk=payment_intent_id)
            )
        except (PaymentIntent.DoesNotExist, TypeError, ValueError) as exc:
            raise CoinRebrandPaymentError(
                "SUI Coin Rebrand checkout was not found."
            ) from exc

        if intent.status not in SUI_RECOVERY_CLAIM_STATUSES:
            raise CoinRebrandPaymentError(
                "This payment is not awaiting historical recovery."
            )

        metadata = dict(intent.metadata or {})
        claims = metadata.get("sui_recovery_claims", [])

        if not isinstance(claims, list) or any(
            not isinstance(claim, dict) for claim in claims
        ):
            raise CoinRebrandPaymentError(
                "Existing recovery information requires FANZ support."
            )

        if any(claim.get("tx_digest") == digest for claim in claims):
            return intent, False

        if len(claims) >= SUI_RECOVERY_CLAIM_LIMIT:
            raise CoinRebrandPaymentError(
                "Recovery submission limit reached. Contact FANZ support."
            )

        metadata["sui_recovery_claims"] = [
            *claims,
            {
                "tx_digest": digest,
                "submitted_at": timezone.now().isoformat(),
                "owner_root_id": user.pk,
                "status": "pending_manual_review",
            },
        ]

        intent.metadata = metadata
        intent.save(update_fields=["metadata", "updated_at"])

        return intent, True


def recoverable_coin_rebrand_payments(*, user, payment_intent_id=None):
    """Read existing external payments; never create or verify a payment."""
    from urllib.parse import urlsplit
    from django.db.models import Q

    intents = PaymentIntent.objects.filter(
        user=user,
        purpose="platform_service",
        amount=REBRAND_USD,
        currency="USD",
        vending_product__product_key="founder-coin-rebrand",
        vending_product__fulfillment_type="coin_rebrand",
        metadata__service=SERVICE_KEY,
        metadata__owner_root_id=user.pk,
        status__in=("created", "invoice_created", "processing", "settled", "fulfilled"),
    ).filter(
        Q(settlement_source=PaymentIntent.SETTLEMENT_BTCPAY,
          metadata__payment_method__in=("btc", "doge"))
        | Q(settlement_source=PaymentIntent.SETTLEMENT_SUI,
            metadata__payment_method="sui")
    ).order_by("-pk")

    if payment_intent_id is not None:
        try:
            intents = intents.filter(pk=int(payment_intent_id))
        except (TypeError, ValueError, OverflowError):
            return []

    payments = []
    for intent in intents:
        metadata = intent.metadata or {}
        try:
            asset, _, _ = validate_coin_rebrand_request(
                user=user,
                asset_id=int(metadata["asset_id"]),
                publication_key=metadata["publication_key"],
                icon_url=metadata["icon_url"],
            )
        except (CoinRebrandPaymentError, EconomyAsset.DoesNotExist,
                KeyError, TypeError, ValueError, OverflowError):
            continue
        if not asset.coin_type:
            continue

        method = metadata["payment_method"]
        invoice_url = ""
        if method in ("btc", "doge") and intent.btcpay_invoice_id:
            try:
                parts = urlsplit(intent.btcpay_checkout_link)
                if (parts.scheme == "https" and parts.hostname
                        and not parts.username and not parts.password):
                    invoice_url = intent.btcpay_checkout_link
            except ValueError:
                pass

        payments.append({
            "intent": intent,
            "asset": asset,
            "method": method,
            "invoice_url": invoice_url,
            "verified": VERIFIED_REBRAND_KEY in metadata,
        })

    return payments


def create_coin_rebrand_vending_checkout(
    *, user, asset_id, publication_key, icon_url, payment_method,
):
    from .models import VendingProduct
    from .vending_services import (
        VendingProductError,
        create_vending_payment_intent,
        prepare_vending_checkout,
    )

    asset, expected_publication_key, normalized_icon_url = (
        validate_coin_rebrand_request(
            user=user, asset_id=asset_id,
            publication_key=publication_key,
            icon_url=icon_url,
            lock_asset=False,
        )
    )

    standalone = asset.founder_account_id is None

    if standalone and payment_method not in ("btc", "doge"):
        raise CoinRebrandPaymentError(
            "Standalone coin rebrands currently accept BTC or DOGE."
        )

    product = VendingProduct.objects.get(
        product_key="founder-coin-rebrand",
        fulfillment_type="coin_rebrand",
        is_active=True,
    )

    if standalone and product.price_usd != REBRAND_USD:
        raise CoinRebrandPaymentError(
            "Standalone coin rebrand price is invalid."
        )

    try:
        with transaction.atomic():
            if standalone:
                from .sui_adapter import get_creator_coin_image_status

                asset, expected_publication_key, normalized_icon_url = (
                    validate_coin_rebrand_request(
                        user=user, asset_id=asset_id,
                        publication_key=publication_key,
                        icon_url=icon_url,
                        lock_asset=True,
                    )
                )
                order = bakery_rebrand_order(asset, user)

                if PaymentIntent.objects.filter(
                    purpose="platform_service",
                    metadata__service=SERVICE_KEY,
                    metadata__asset_id=asset.pk,
                ).exclude(
                    metadata__has_key=VERIFIED_REBRAND_KEY,
                ).exists():
                    raise CoinRebrandPaymentError(
                        "A rebrand checkout already exists. "
                        "Resume or reconcile it before paying again."
                    )

                image = get_creator_coin_image_status(
                    expected_publication_key
                ).get("coin_image", {})

                if (
                    image.get("metadata_cap_owner") != order.recipient_address
                    or image.get("next_image_action") != "rebrand"
                    or image.get("next_image_price_usd") != "5.00"
                ):
                    raise CoinRebrandPaymentError(
                        "Current coin branding authority requires reconciliation."
                    )

            intent = create_vending_payment_intent(
                product=product,
                buyer=user,
                payment_method=payment_method,
                purpose="platform_service",
                metadata={
                    "service": SERVICE_KEY,
                    "asset_id": asset.pk,
                    "publication_key": expected_publication_key,
                    "icon_url": normalized_icon_url,
                    "owner_root_id": user.pk,
                    "storefront": "founder_bakery",
                },
            )

        # Preserve the reserved intent if invoice preparation fails.
        # Never blindly create a second external invoice.
        intent = prepare_vending_checkout(payment_intent=intent)

    except VendingProductError as exc:
        raise CoinRebrandPaymentError(str(exc)) from exc

    return intent


@transaction.atomic
def purchase_coin_rebrand_with_credits(
    *,
    user,
    asset_id,
    publication_key,
    icon_url,
    allow_new_purchase=True,
):
    """
    Create or reuse one exact paid FANZ Bakery entitlement.

    The entitlement is bound to:
      - owner
      - asset
      - publication
      - exact icon URL

    Repeated calls for the same exact request are idempotent.
    """

    (
        asset,
        expected_publication_key,
        normalized_icon_url,
    ) = validate_coin_rebrand_request(
        user=user,
        asset_id=asset_id,
        publication_key=publication_key,
        icon_url=icon_url,
        lock_asset=True,
    )

    if asset.founder_account_id is None:
        raise CoinRebrandPaymentError(
            "FANZ Credits cannot purchase standalone coin rebrands."
        )

    founder = asset.founder_account

    #
    # Exact-entitlement idempotency.
    #
    existing = (
        PaymentIntent.objects
        .filter(
            user=user,
            purpose="platform_service",
            settlement_source=(
                PaymentIntent.SETTLEMENT_INTERNAL
            ),
            amount=REBRAND_USD,
            currency="USD",
            status="fulfilled",
            metadata__service=SERVICE_KEY,
            metadata__asset_id=asset.pk,
            metadata__publication_key=(
                expected_publication_key
            ),
            metadata__icon_url=normalized_icon_url,
            metadata__owner_root_id=user.pk,
        )
        .order_by("-id")
        .first()
    )

    if existing is not None:
        return existing, False

    # The relocated public Coin Bakery no longer offers new credit-funded
    # rebrands. Keep exact already-paid entitlements resumable without charge.
    if not allow_new_purchase:
        raise CoinRebrandPaymentError(
            "Choose SUI, BTC or DOGE for a new Coin Rebrand."
        )

    system_wallet = get_system_wallet()

    wallet_ids = sorted({
        system_wallet.pk,
        BidWallet.objects.get(user=user).pk,
    })

    locked_wallets = {
        wallet.pk: wallet
        for wallet in (
            BidWallet.objects
            .select_for_update()
            .filter(pk__in=wallet_ids)
            .order_by("pk")
        )
    }

    buyer_wallet = next(
        (
            wallet
            for wallet in locked_wallets.values()
            if wallet.user_id == user.pk
        ),
        None,
    )

    platform_wallet = locked_wallets.get(
        system_wallet.pk
    )

    if buyer_wallet is None:
        raise CoinRebrandPaymentError(
            "Buyer wallet could not be locked."
        )

    if platform_wallet is None:
        raise CoinRebrandPaymentError(
            "FANZ platform wallet could not be locked."
        )

    if buyer_wallet.pk == platform_wallet.pk:
        raise CoinRebrandPaymentError(
            "Platform wallet cannot purchase a Bakery rebrand."
        )

    if buyer_wallet.credits < REBRAND_CREDITS:
        raise CoinRebrandPaymentError(
            "Insufficient FANZ Credits. "
            "Coin rebrand costs 100 credits ($5.00)."
        )

    buyer_wallet.credits -= REBRAND_CREDITS
    platform_wallet.credits += REBRAND_CREDITS

    buyer_wallet.save(
        update_fields=["credits"]
    )
    platform_wallet.save(
        update_fields=["credits"]
    )

    wallet_tx = WalletTransaction.objects.create(
        sender=buyer_wallet,
        receiver=platform_wallet,
        amount=REBRAND_CREDITS,
        transaction_type="purchase",
        reference=(
            "FANZ Bakery coin rebrand: "
            f"@{founder.handle}; "
            f"asset={asset.pk}; "
            f"publication={expected_publication_key}; "
            f"icon={normalized_icon_url}"
        ),
    )

    now = timezone.now()

    intent = PaymentIntent.objects.create(
        user=user,
        purpose="platform_service",
        status="fulfilled",
        amount=REBRAND_USD,
        currency="USD",
        settlement_source=(
            PaymentIntent.SETTLEMENT_INTERNAL
        ),
        settlement_reference=(
            f"wallet-transaction:{wallet_tx.pk}"
        ),
        metadata={
            "service": SERVICE_KEY,
            "asset_id": asset.pk,
            "publication_key":
                expected_publication_key,
            "icon_url":
                normalized_icon_url,
            "owner_root_id":
                user.pk,
            "wallet_transaction_id":
                wallet_tx.pk,
            "payment_method":
                "credits",
            "credits_charged":
                REBRAND_CREDITS,
        },
        paid_at=now,
        fulfilled_at=now,
    )

    return intent, True
