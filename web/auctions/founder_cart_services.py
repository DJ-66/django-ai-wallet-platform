from django.core.exceptions import ValidationError
from django.db import transaction
from datetime import timedelta
from decimal import Decimal
import hashlib
import secrets
from django.utils import timezone
from .founder_vending import (
    founder_budget_quote,
    founder_coin_identity,
)
from .payment_policy import (
    CONTEXT_PLATFORM_FOUNDER,
    payment_method_allowed,
    seller_is_platform,
)

from .models import (
    BidWallet,
    FounderAccount,
    FounderCart,
    FounderCartItem,
    FounderGiftClaim,
    FounderListing,
    FounderOwnershipLedger,
    FounderPriceMemory,
    FounderVendingHold,
    PaymentIntent,
    WalletTransaction,
)
from .founder_services import (
    PROTECTED_FOUNDER_HANDLES,
    is_protected_founder_handle,
    is_protected_founder,
    normalize_owner_root,
)
from .founder_ledger import append_founder_ownership_ledger


FOUNDER_RESERVATION_TTL = timedelta(hours=1)
FOUNDER_PRICE_MEMORY_TTL = timedelta(hours=4)
from .utils import get_system_wallet

class FounderCartError(RuntimeError):
    pass


def _normalize_checkout_origin(origin, sui_recipient_address):
    has_address = bool((sui_recipient_address or "").strip())

    if origin in (None, ""):
        # Compatible with existing callers that omitted a surface marker.
        return (
            FounderCartItem.CHECKOUT_SUI if has_address
            else FounderCartItem.CHECKOUT_TIENDA
        )

    if origin not in (
        FounderCartItem.CHECKOUT_TIENDA,
        FounderCartItem.CHECKOUT_SUI,
    ):
        raise FounderCartError("Invalid Founder checkout origin.")

    if origin == FounderCartItem.CHECKOUT_TIENDA and has_address:
        raise FounderCartError("Use the Sui Coin Bakery for coin recipients.")

    return origin


FOUNDER_GIFT_CLAIM_TTL = timedelta(days=30)


def _gift_token_hash(token):
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()


def _create_pending_founder_gift_claim(
    *,
    item,
    founder,
    purchaser,
):
    if item.purchase_mode != FounderCartItem.MODE_GIFT:
        return None, None

    recipient_email = (
        item.gift_recipient_email or ""
    ).strip().lower()

    if not recipient_email:
        raise FounderCartError(
            "Gift purchase has no recipient email."
        )

    existing = (
        FounderGiftClaim.objects
        .select_for_update()
        .filter(cart_item=item)
        .first()
    )

    if existing is not None:
        return existing, None

    raw_token = secrets.token_urlsafe(32)

    claim = FounderGiftClaim.objects.create(
        cart_item=item,
        founder_account=founder,
        purchaser=purchaser,
        recipient_name=(
            item.gift_recipient_name or ""
        ).strip(),
        recipient_email=recipient_email,
        gift_message=(
            item.gift_message or ""
        ).strip(),
        suggested_sui_address=(
            item.sui_recipient_address or ""
        ).strip(),
        token_hash=_gift_token_hash(
            raw_token
        ),
        status=FounderGiftClaim.STATUS_PENDING,
        expires_at=(
            timezone.now()
            + FOUNDER_GIFT_CLAIM_TTL
        ),
    )

    return claim, raw_token


def _send_post_purchase_gift_email(
    claim_id,
    raw_token,
):
    from .founder_gift_services import (
        send_founder_gift_claim_email,
    )

    try:
        send_founder_gift_claim_email(
            claim_id=claim_id,
            raw_token=raw_token,
        )
    except Exception as exc:
        print(
            "FOUNDER GIFT EMAIL FAILED:",
            claim_id,
            str(exc),
        )


def _create_post_purchase_starter_grant(
    payment_intent_id,
):
    from .models import PaymentIntent
    from .sui_grant_services import (
        grant_starter_sui_for_payment_intent,
    )

    intent = PaymentIntent.objects.get(
        pk=payment_intent_id
    )

    item = intent.founder_cart_item

    grant_starter_sui_for_payment_intent(
        payment_intent=intent,
        payment_method=item.payment_method,
        sui_address=item.sui_recipient_address,
    )


def _create_post_purchase_coin_draft(cart_item_id):
    from .founder_coin_services import (
        create_coin_draft_for_purchased_cart_item,
    )

    item = FounderCartItem.objects.get(
        pk=cart_item_id
    )

    create_coin_draft_for_purchased_cart_item(
        cart_item=item,
    )

def _active_listing_for_handle(handle):
    return (
        FounderListing.objects
        .select_related("founder_account")
        .filter(
            founder_account__handle=handle,
            status=FounderListing.STATUS_ACTIVE,
        )
        .first()
    )


@transaction.atomic
def get_or_create_open_founder_cart(purchaser):
    cart = (
        FounderCart.objects
        .select_for_update()
        .filter(
            purchaser=purchaser,
            status=FounderCart.STATUS_OPEN,
        )
        .order_by("-created_at")
        .first()
    )

    if cart:
        return cart, False

    return (
        FounderCart.objects.create(
            purchaser=purchaser,
        ),
        True,
    )


@transaction.atomic
def create_founder_vending_reservation(
    *,
    purchaser,
    wanted_handle,
    budget_credits,
    payment_method=FounderCartItem.PAYMENT_CREDITS,
    purchase_mode=FounderCartItem.MODE_SELF,
    checkout_origin=None,
    sui_recipient_address="",
    gift_recipient_name="",
    gift_recipient_email="",
    gift_message="",
):
    from django.conf import settings

    if getattr(settings, "COIN_BAKERY_V2_ENABLED", False):
        if (
            (sui_recipient_address or "").strip()
            or str(checkout_origin or "").strip().lower() == "sui"
        ):
            raise FounderCartError(
                "New coins are purchased separately from the SUI Coin Bakery."
            )

    checkout_origin = _normalize_checkout_origin(
        checkout_origin, sui_recipient_address
    )
    buyer_root = normalize_owner_root(purchaser)

    if not payment_method_allowed(
        context=CONTEXT_PLATFORM_FOUNDER,
        payment_method=payment_method,
        seller_is_platform=True,
    ):
        raise FounderCartError(
            "Unsupported Founder payment method."
        )

    identity = founder_coin_identity(
        wanted_handle
    )

    if identity.handle in PROTECTED_FOUNDER_HANDLES:
        raise FounderCartError(
            f"@{identity.handle} is a protected FANZ identity."
        )

    # Dynamic budget vending owns only the 3-4 character
    # Founder namespace. 1-2 character Founder properties
    # are reserved Premium / Fixed Tienda inventory.
    if len(identity.handle) < 3:
        raise FounderCartError(
            "1-2 character Founder names are Premium "
            "Fixed Price properties. Find them through "
            "Founder search or the Premium listings."
        )

    quote = founder_budget_quote(
        budget_credits
    )

    if quote.suggest_swamp:
        raise FounderCartError(
            "Budget does not qualify for a custom Founder reservation."
        )

    budget = quote.budget_credits
    proposed_list_price = quote.list_price_credits

    now = timezone.now()

    memory = (
        FounderPriceMemory.objects
        .select_for_update()
        .filter(
            buyer_root=buyer_root,
            wanted_handle=identity.handle,
        )
        .first()
    )

    if memory and memory.expires_at <= now:
        memory.delete()
        memory = None

    if memory:
        effective_list_price = (
            memory.list_price_credits
        )

        if budget < effective_list_price:
            raise FounderCartError(
                "Budget is below the active List Price "
                "for this Founder handle."
            )
    else:
        effective_list_price = proposed_list_price

    wallet = None

    if payment_method == FounderCartItem.PAYMENT_CREDITS:
        wallet = (
            BidWallet.objects
            .select_for_update()
            .filter(user=buyer_root)
            .first()
        )

        if wallet is None:
            raise FounderCartError(
                "Buyer has no FANZ credit wallet."
            )

        if wallet.credits < budget:
            raise FounderCartError(
                "Available FANZ credits are below "
                "the submitted budget."
            )

    cart, _ = get_or_create_open_founder_cart(
        purchaser
    )

    existing = (
        cart.items
        .select_for_update()
        .filter(
            wanted_handle=identity.handle
        )
        .first()
    )

    if existing is not None:
        raise FounderCartError(
            f"@{identity.handle} is already in this cart."
        )

    active_other_reservation = (
        FounderCartItem.objects
        .select_for_update()
        .filter(
            wanted_handle=identity.handle,
            status=FounderCartItem.STATUS_QUOTED,
            reservation_expires_at__gt=now,
        )
        .exclude(
            cart__purchaser=purchaser
        )
        .first()
    )

    if active_other_reservation is not None:
        raise FounderCartError(
            f"@{identity.handle} is temporarily reserved."
        )

    founder = (
        FounderAccount.objects
        .select_for_update()
        .filter(
            handle=identity.handle,
        )
        .first()
    )

    if founder is not None:
        active_listing = (
            FounderListing.objects
            .select_for_update()
            .filter(
                founder_account=founder,
                status=FounderListing.STATUS_ACTIVE,
            )
            .first()
        )

        platform_user = (
            get_system_wallet().user
        )

        platform_tienda_inventory = (
            founder.owner_root_id
            == platform_user.pk
            and active_listing is not None
            and active_listing.listing_source
            == FounderListing.SOURCE_TIENDA
            and active_listing.seller_root_id
            == platform_user.pk
        )

        if (
            founder.owner_root_id is not None
            and not platform_tienda_inventory
        ):
            raise FounderCartError(
                f"@{identity.handle} is already owned."
            )

        if (
            not platform_tienda_inventory
            and founder.status not in {
                FounderAccount.STATUS_AVAILABLE,
                FounderAccount.STATUS_TREASURY,
                FounderAccount.STATUS_RESERVED,
            }
        ):
            raise FounderCartError(
                f"@{identity.handle} is not available "
                "for vending."
            )

    reservation_expires_at = (
        now + FOUNDER_RESERVATION_TTL
    )

    if memory:
        price_memory_expires_at = memory.expires_at
    else:
        price_memory_expires_at = (
            now + FOUNDER_PRICE_MEMORY_TTL
        )

    item = FounderCartItem(
        cart=cart,
        wanted_handle=identity.handle,
        budget_credits=budget,
        list_price_credits=effective_list_price,
        payment_method=payment_method,
        purchase_mode=purchase_mode,
        checkout_origin=checkout_origin,
        legacy_matching_coin_allowed=not getattr(
            settings, "COIN_BAKERY_V2_ENABLED", False
        ),
        sui_recipient_address=(
            sui_recipient_address or ""
        ).strip(),
        gift_recipient_name=(
            gift_recipient_name or ""
        ).strip(),
        gift_recipient_email=(
            gift_recipient_email or ""
        ).strip(),
        gift_message=(
            gift_message or ""
        ).strip(),
        status=FounderCartItem.STATUS_QUOTED,
        quoted_at=now,
        reservation_expires_at=(
            reservation_expires_at
        ),
        price_memory_expires_at=(
            price_memory_expires_at
        ),
    )

    try:
        item.full_clean()
    except ValidationError as exc:
        raise FounderCartError(
            str(exc)
        ) from exc

    if payment_method == FounderCartItem.PAYMENT_CREDITS:
        wallet.credits -= budget
        wallet.save(
            update_fields=["credits"]
        )

    item.save()

    if founder is None:
        founder = FounderAccount.objects.create(
            handle=identity.handle,
            status=FounderAccount.STATUS_RESERVED,
        )
    else:
        founder.status = FounderAccount.STATUS_RESERVED
        founder.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

    hold = None

    if payment_method == FounderCartItem.PAYMENT_CREDITS:
        hold = FounderVendingHold.objects.create(
            cart_item=item,
            wallet=wallet,
            amount_credits=budget,
            status=FounderVendingHold.STATUS_HELD,
        )

    if memory is None:
        memory = FounderPriceMemory.objects.create(
            buyer_root=buyer_root,
            wanted_handle=identity.handle,
            list_price_credits=(
                effective_list_price
            ),
            expires_at=(
                price_memory_expires_at
            ),
        )

    return {
        "cart": cart,
        "item": item,
        "hold": hold,
        "memory": memory,
        "identity": identity,
        "buyer_root": buyer_root,
        "founder_account": founder,
    }


@transaction.atomic
def create_external_founder_payment_intent(
    *,
    purchaser,
    cart_item_id,
):
    """
    Create the durable PaymentIntent for an externally funded
    platform Founder vending purchase.

    Credits intentionally never enter this path.
    """

    buyer_root = normalize_owner_root(purchaser)

    item = (
        FounderCartItem.objects
        .select_for_update(of=("self",))
        .select_related(
            "cart__purchaser",
            "payment_intent",
        )
        .get(pk=cart_item_id)
    )

    item_buyer_root = normalize_owner_root(
        item.cart.purchaser
    )

    if item_buyer_root.pk != buyer_root.pk:
        raise FounderCartError(
            "Founder reservation does not belong "
            "to this buyer."
        )

    if is_protected_founder_handle(item.wanted_handle):
        raise FounderCartError(
            "Protected Founder property cannot be purchased; "
            "existing payments require operator reconciliation."
        )

    if item.status != FounderCartItem.STATUS_QUOTED:
        raise FounderCartError(
            "Founder reservation is not awaiting payment."
        )

    if (
        item.reservation_expires_at is not None
        and item.reservation_expires_at <= timezone.now()
    ):
        raise FounderCartError(
            "Founder reservation has expired."
        )

    if (
        item.payment_method
        == FounderCartItem.PAYMENT_CREDITS
    ):
        raise FounderCartError(
            "FANZ Credits purchases use the "
            "internal Founder purchase path."
        )

    if item.payment_method not in {
        FounderCartItem.PAYMENT_BTC,
        FounderCartItem.PAYMENT_DOGE,
        FounderCartItem.PAYMENT_SUI,
    }:
        raise FounderCartError(
            "Unsupported external Founder payment method."
        )

    if not item.list_price_credits:
        raise FounderCartError(
            "Founder reservation has no List Price."
        )

    if item.payment_intent_id:
        return item.payment_intent, False

    amount_usd = (
        Decimal(item.list_price_credits)
        / Decimal("20")
    ).quantize(
        Decimal("0.01")
    )

    settlement_source = (
        PaymentIntent.SETTLEMENT_SUI
        if (
            item.payment_method
            == FounderCartItem.PAYMENT_SUI
        )
        else PaymentIntent.SETTLEMENT_BTCPAY
    )

    intent = PaymentIntent.objects.create(
        user=buyer_root,
        purpose="founder_purchase",
        status="created",
        amount=amount_usd,
        currency="USD",
        settlement_source=settlement_source,
        metadata={
            "founder_cart_item_id": item.pk,
            "wanted_handle": item.wanted_handle,
            "list_price_credits":
                item.list_price_credits,
            "payment_method":
                item.payment_method,
        },
    )

    item.payment_intent = intent
    item.save(
        update_fields=[
            "payment_intent",
            "updated_at",
        ]
    )

    return intent, True


def _protected_external_obligation(item):
    return is_protected_founder_handle(item.wanted_handle) and (
        item.payment_intent_id is not None
        or item.payment_method != FounderCartItem.PAYMENT_CREDITS
    )


def _release_vending_hold(*, item, final_status):
    if _protected_external_obligation(item):
        raise FounderCartError(
            "Protected Founder payment requires operator reconciliation."
        )

    hold = (
        FounderVendingHold.objects
        .select_for_update()
        .select_related("wallet")
        .filter(
            cart_item=item,
        )
        .first()
    )

    if hold is None:
        raise FounderCartError(
            "Founder reservation has no credit hold."
        )

    if hold.status == FounderVendingHold.STATUS_RELEASED:
        if item.status != final_status:
            item.status = final_status
            item.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

        return hold, False

    if hold.status != FounderVendingHold.STATUS_HELD:
        raise FounderCartError(
            "Founder reservation credit hold "
            "cannot be released."
        )

    wallet = (
        BidWallet.objects
        .select_for_update()
        .get(pk=hold.wallet_id)
    )

    wallet.credits += hold.amount_credits
    wallet.save(
        update_fields=["credits"]
    )

    hold.status = FounderVendingHold.STATUS_RELEASED
    hold.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    item.status = final_status
    item.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    founder = (
        FounderAccount.objects
        .select_for_update()
        .filter(
            handle=item.wanted_handle,
            status=FounderAccount.STATUS_RESERVED,
            owner_root__isnull=True,
        )
        .first()
    )

    if founder is not None and not is_protected_founder(founder):
        founder.status = FounderAccount.STATUS_AVAILABLE
        founder.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

    return hold, True


@transaction.atomic
def cancel_founder_vending_reservation(
    *,
    purchaser,
    cart_item_id,
):
    buyer_root = normalize_owner_root(purchaser)

    item = (
        FounderCartItem.objects
        .select_for_update()
        .select_related("cart__purchaser")
        .get(pk=cart_item_id)
    )

    item_buyer_root = normalize_owner_root(
        item.cart.purchaser
    )

    if item_buyer_root.pk != buyer_root.pk:
        raise FounderCartError(
            "Founder reservation does not belong "
            "to this buyer."
        )

    if item.status == FounderCartItem.STATUS_PURCHASED:
        raise FounderCartError(
            "Purchased Founder reservations "
            "cannot be cancelled."
        )

    if item.status == FounderCartItem.STATUS_EXPIRED:
        return item, False

    if item.status == FounderCartItem.STATUS_CANCELLED:
        return item, False

    if item.status != FounderCartItem.STATUS_QUOTED:
        raise FounderCartError(
            "Only quoted Founder reservations "
            "can be cancelled."
        )

    _release_vending_hold(
        item=item,
        final_status=FounderCartItem.STATUS_CANCELLED,
    )

    return item, True


@transaction.atomic
def expire_founder_vending_reservations(
    *,
    now=None,
    credits_only=False,
):
    now = now or timezone.now()

    candidates = FounderCartItem.objects.filter(
        status=FounderCartItem.STATUS_QUOTED,
        reservation_expires_at__lte=now,
    )

    if credits_only:
        candidates = candidates.filter(
            payment_method=FounderCartItem.PAYMENT_CREDITS,
            payment_intent__isnull=True,
            credit_hold__status=FounderVendingHold.STATUS_HELD,
        )

    item_ids = list(
        candidates.values_list("pk", flat=True)
    )

    expired_count = 0

    for item_id in item_ids:
        item = (
            FounderCartItem.objects
            .select_for_update()
            .get(pk=item_id)
        )

        # Recheck after obtaining the row lock.
        if item.status != FounderCartItem.STATUS_QUOTED:
            continue

        if (
            item.reservation_expires_at is None
            or item.reservation_expires_at > now
        ):
            continue

        # Never expire or release a linked protected payment obligation.
        if _protected_external_obligation(item):
            continue

        if is_protected_founder_handle(item.wanted_handle) and not (
            FounderVendingHold.objects.filter(
                cart_item=item, status=FounderVendingHold.STATUS_HELD,
            ).exists()
        ):
            continue

        if credits_only:
            if (
                item.payment_method != FounderCartItem.PAYMENT_CREDITS
                or item.payment_intent_id is not None
            ):
                continue

            # Lock the corresponding Founder property before checking
            # whether another current reservation protects it.
            list(
                FounderAccount.objects.select_for_update()
                .filter(handle=item.wanted_handle)
            )

            if FounderCartItem.objects.filter(
                wanted_handle=item.wanted_handle,
                status=FounderCartItem.STATUS_QUOTED,
                reservation_expires_at__gt=timezone.now(),
            ).exclude(pk=item.pk).exists():
                continue

            if not FounderVendingHold.objects.filter(
                cart_item=item,
                status=FounderVendingHold.STATUS_HELD,
            ).exists():
                continue

        _release_vending_hold(
            item=item,
            final_status=FounderCartItem.STATUS_EXPIRED,
        )

        expired_count += 1

    return expired_count

@transaction.atomic
def add_founder_cart_item(
    *,
    purchaser,
    wanted_handle,
    budget_credits,
    purchase_mode=FounderCartItem.MODE_SELF,
    checkout_origin=None,
    sui_recipient_address="",
    gift_recipient_name="",
    gift_recipient_email="",
    gift_message="",
):
    from django.conf import settings

    if getattr(settings, "COIN_BAKERY_V2_ENABLED", False):
        if (
            (sui_recipient_address or "").strip()
            or str(checkout_origin or "").strip().lower() == "sui"
        ):
            raise FounderCartError(
                "New coins are purchased separately from the SUI Coin Bakery."
            )

    checkout_origin = _normalize_checkout_origin(
        checkout_origin, sui_recipient_address
    )
    identity = founder_coin_identity(
        wanted_handle
    )

    if identity.handle in PROTECTED_FOUNDER_HANDLES:
        raise FounderCartError(
            f"@{identity.handle} is a protected FANZ identity."
        )

    quote = founder_budget_quote(
        budget_credits
    )

    cart, _ = get_or_create_open_founder_cart(
        purchaser
    )

    if cart.items.filter(
        wanted_handle=identity.handle
    ).exists():
        raise FounderCartError(
            f"@{identity.handle} is already in this cart."
        )

    listing = _active_listing_for_handle(
        identity.handle
    )

    if quote.suggest_swamp:
        status = (
            FounderCartItem.STATUS_SWAMP_SUGGESTED
        )
        list_price = None

    elif listing is None:
        # Valid Founder request, but no currently saleable
        # listing has been resolved yet.
        status = FounderCartItem.STATUS_PENDING
        list_price = quote.list_price_credits

    else:
        status = FounderCartItem.STATUS_AVAILABLE
        list_price = quote.list_price_credits

    item = FounderCartItem(
        cart=cart,
        wanted_handle=identity.handle,
        budget_credits=quote.budget_credits,
        list_price_credits=list_price,
        purchase_mode=purchase_mode,
        checkout_origin=checkout_origin,
        legacy_matching_coin_allowed=not getattr(
            settings, "COIN_BAKERY_V2_ENABLED", False
        ),
        sui_recipient_address=(
            sui_recipient_address or ""
        ).strip(),
        gift_recipient_name=(
            gift_recipient_name or ""
        ).strip(),
        gift_recipient_email=(
            gift_recipient_email or ""
        ).strip(),
        gift_message=(
            gift_message or ""
        ).strip(),
        status=status,
    )

    try:
        item.full_clean()
    except ValidationError as exc:
        raise FounderCartError(
            str(exc)
        ) from exc

    item.save()

    return {
        "cart": cart,
        "item": item,
        "identity": identity,
        "quote": quote,
        "listing": listing,
    }


@transaction.atomic
def fulfill_external_founder_vending_purchase(
    *,
    payment_intent,
):
    """
    Finalize a platform Founder vending purchase funded
    through BTC, DOGE, or SUI.

    No FANZ Credits or FounderVendingHold participate in
    this settlement path.
    """

    if payment_intent.purpose != "founder_purchase":
        raise FounderCartError(
            "PaymentIntent is not a Founder purchase."
        )

    if payment_intent.status not in {
        "settled",
        "fulfilled",
    }:
        raise FounderCartError(
            "Founder PaymentIntent is not settled."
        )

    try:
        item = (
            FounderCartItem.objects
            .select_for_update(of=("self",))
            .select_related(
                "cart__purchaser",
                "payment_intent",
            )
            .get(
                payment_intent=payment_intent
            )
        )
    except FounderCartItem.DoesNotExist as exc:
        raise FounderCartError(
            "Founder PaymentIntent has no cart item."
        ) from exc

    if is_protected_founder_handle(item.wanted_handle):
        raise FounderCartError(
            "Protected Founder property cannot be purchased; "
            "existing payments require operator reconciliation."
        )

    if item.status == FounderCartItem.STATUS_PURCHASED:
        return {
            "purchased": False,
            "already_purchased": True,
            "item": item,
        }

    if item.status != FounderCartItem.STATUS_QUOTED:
        raise FounderCartError(
            "Founder reservation is not purchasable."
        )

    if item.payment_method not in {
        FounderCartItem.PAYMENT_BTC,
        FounderCartItem.PAYMENT_DOGE,
        FounderCartItem.PAYMENT_SUI,
    }:
        raise FounderCartError(
            "Founder external fulfillment requires "
            "BTC, DOGE, or SUI."
        )

    buyer_root = normalize_owner_root(
        item.cart.purchaser
    )

    if (
        payment_intent.user_id is None
        or payment_intent.user_id
        != buyer_root.pk
    ):
        raise FounderCartError(
            "Founder PaymentIntent buyer does not "
            "match the reservation buyer."
        )

    metadata = payment_intent.metadata or {}

    if (
        str(
            metadata.get(
                "payment_method",
                "",
            )
        ).strip().lower()
        != item.payment_method
    ):
        raise FounderCartError(
            "Founder PaymentIntent payment method "
            "does not match the reservation."
        )

    try:
        metadata_item_id = int(
            metadata.get(
                "founder_cart_item_id"
            )
        )
    except (TypeError, ValueError) as exc:
        raise FounderCartError(
            "Founder PaymentIntent has invalid "
            "cart metadata."
        ) from exc

    if metadata_item_id != item.pk:
        raise FounderCartError(
            "Founder PaymentIntent cart metadata "
            "does not match the reservation."
        )

    list_price = int(
        item.list_price_credits or 0
    )

    if list_price < 200:
        raise FounderCartError(
            "Founder List Price is invalid."
        )

    try:
        metadata_list_price = int(
            metadata.get(
                "list_price_credits"
            )
        )
    except (TypeError, ValueError) as exc:
        raise FounderCartError(
            "Founder PaymentIntent has invalid "
            "List Price metadata."
        ) from exc

    if metadata_list_price != list_price:
        raise FounderCartError(
            "Founder PaymentIntent List Price "
            "does not match the reservation."
        )

    founder = (
        FounderAccount.objects
        .select_for_update()
        .get(handle=item.wanted_handle)
    )

    if is_protected_founder(founder):
        raise FounderCartError("Protected Founder property cannot transfer.")

    if (
        founder.status
        != FounderAccount.STATUS_RESERVED
    ):
        raise FounderCartError(
            f"@{founder.handle} is no longer reserved."
        )

    system_wallet = get_system_wallet()
    platform_user = system_wallet.user

    if (
        founder.owner_root_id is not None
        and founder.owner_root_id != platform_user.pk
    ):
        raise FounderCartError(
            f"@{founder.handle} is already owned."
        )

    if buyer_root.pk == platform_user.pk:
        raise FounderCartError(
            "The FANZ platform cannot purchase "
            "Founder vending inventory."
        )

    founder.owner_root = buyer_root
    founder.status = FounderAccount.STATUS_OWNED

    founder.save(
        update_fields=[
            "owner_root",
            "status",
            "updated_at",
        ]
    )

    ledger_record = append_founder_ownership_ledger(
        founder_account=founder,
        seller_root=platform_user,
        buyer_root=buyer_root,
        transfer_type=(
            FounderOwnershipLedger
            .TRANSFER_TREASURY_RELEASE
        ),
        sale_price_credits=list_price,
        platform_fee_credits=0,
        seller_proceeds_credits=list_price,
        wallet_transaction_ids=[],
        metadata_snapshot={
            "seller_username":
                platform_user.username,
            "buyer_username":
                buyer_root.username,
            "handle":
                founder.handle,
            "vending":
                True,
            "external_payment":
                True,
            "cart_item_id":
                item.pk,
            "payment_intent_id":
                payment_intent.pk,
            "payment_method":
                item.payment_method,
            "settlement_source":
                payment_intent.settlement_source,
            "settlement_reference":
                payment_intent.settlement_reference,
        },
    )

    from .affiliate_commissions import (
        record_original_founder_sale,
    )
    record_original_founder_sale(ledger_record)

    item.status = FounderCartItem.STATUS_PURCHASED

    item.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    gift_claim = None

    if item.purchase_mode == FounderCartItem.MODE_GIFT:
        gift_claim, gift_token = (
            _create_pending_founder_gift_claim(
                item=item,
                founder=founder,
                purchaser=buyer_root,
            )
        )

        if gift_token:
            transaction.on_commit(
                lambda claim_id=gift_claim.pk,
                raw_token=gift_token: (
                    _send_post_purchase_gift_email(
                        claim_id,
                        raw_token,
                    )
                )
            )

    if (
        item.purchase_mode
        != FounderCartItem.MODE_GIFT
        and item.sui_recipient_address
    ):
        transaction.on_commit(
            lambda item_id=item.pk: (
                _create_post_purchase_coin_draft(
                    item_id
                )
            )
        )

        transaction.on_commit(
            lambda intent_id=payment_intent.pk: (
                _create_post_purchase_starter_grant(
                    intent_id
                )
            )
        )

    return {
        "purchased": True,
        "already_purchased": False,
        "item": item,
        "founder_account": founder,
        "buyer_root": buyer_root,
        "sale_price_credits": list_price,
        "ledger_record": ledger_record,
        "gift_claim": gift_claim,
    }


@transaction.atomic
def purchase_founder_vending_reservation(
    *,
    purchaser,
    cart_item_id,
    now=None,
):
    now = now or timezone.now()
    buyer_root = normalize_owner_root(purchaser)

    item = (
        FounderCartItem.objects
        .select_for_update()
        .select_related("cart__purchaser")
        .get(pk=cart_item_id)
    )

    if (
        item.payment_method
        != FounderCartItem.PAYMENT_CREDITS
    ):
        raise FounderCartError(
            "External Founder payment must complete "
            "through its payment checkout."
        )

    item_buyer_root = normalize_owner_root(
        item.cart.purchaser
    )

    if item_buyer_root.pk != buyer_root.pk:
        raise FounderCartError(
            "Founder reservation does not belong "
            "to this buyer."
        )

    if item.status == FounderCartItem.STATUS_PURCHASED:
        return {
            "purchased": False,
            "already_purchased": True,
            "expired": False,
            "item": item,
        }

    if is_protected_founder_handle(item.wanted_handle):
        raise FounderCartError(
            "Protected Founder property cannot be purchased; "
            "existing payments require operator reconciliation."
        )

    if item.status != FounderCartItem.STATUS_QUOTED:
        raise FounderCartError(
            "Founder reservation is not purchasable."
        )

    if (
        item.reservation_expires_at is None
        or item.reservation_expires_at <= now
    ):
        _release_vending_hold(
            item=item,
            final_status=FounderCartItem.STATUS_EXPIRED,
        )

        return {
            "purchased": False,
            "already_purchased": False,
            "expired": True,
            "item": item,
        }

    hold = (
        FounderVendingHold.objects
        .select_for_update()
        .get(cart_item=item)
    )

    if hold.status != FounderVendingHold.STATUS_HELD:
        raise FounderCartError(
            "Founder reservation funds are not held."
        )

    list_price = int(
        item.list_price_credits or 0
    )

    if list_price < 200:
        raise FounderCartError(
            "Founder List Price is invalid."
        )

    if hold.amount_credits < list_price:
        raise FounderCartError(
            "Founder reservation hold is below "
            "the List Price."
        )

    founder = (
        FounderAccount.objects
        .select_for_update()
        .get(handle=item.wanted_handle)
    )

    if is_protected_founder(founder):
        raise FounderCartError("Protected Founder property cannot transfer.")

    if founder.status != FounderAccount.STATUS_RESERVED:
        raise FounderCartError(
            f"@{founder.handle} is no longer reserved."
        )

    system_wallet = get_system_wallet()
    platform_user = system_wallet.user

    if (
        founder.owner_root_id is not None
        and founder.owner_root_id != platform_user.pk
    ):
        raise FounderCartError(
            f"@{founder.handle} is already owned."
        )

    if buyer_root.pk == platform_user.pk:
        raise FounderCartError(
            "The FANZ platform cannot purchase "
            "Founder vending inventory."
        )

    wallet_ids = sorted({
        hold.wallet_id,
        system_wallet.pk,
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

    buyer_wallet = locked_wallets.get(
        hold.wallet_id
    )

    platform_wallet = locked_wallets.get(
        system_wallet.pk
    )

    if buyer_wallet is None:
        raise FounderCartError(
            "Reserved buyer wallet could not be locked."
        )

    if platform_wallet is None:
        raise FounderCartError(
            "FANZ platform wallet could not be locked."
        )

    if buyer_wallet.user_id != buyer_root.pk:
        raise FounderCartError(
            "Founder hold does not belong "
            "to the authoritative buyer wallet."
        )

    refund_credits = (
        hold.amount_credits - list_price
    )

    # Full Budget was removed when the reservation
    # was created. Never debit the buyer again.
    platform_wallet.credits += list_price

    if refund_credits:
        buyer_wallet.credits += refund_credits

    platform_wallet.save(
        update_fields=["credits"]
    )

    if refund_credits:
        buyer_wallet.save(
            update_fields=["credits"]
        )

    purchase_tx = WalletTransaction.objects.create(
        sender=buyer_wallet,
        receiver=platform_wallet,
        amount=list_price,
        transaction_type="purchase",
        reference=(
            f"Founder vending purchase "
            f"@{founder.handle}: "
            f"budget={hold.amount_credits}; "
            f"price={list_price}; "
            f"refund={refund_credits}"
        ),
    )

    founder.owner_root = buyer_root
    founder.status = FounderAccount.STATUS_OWNED

    founder.save(
        update_fields=[
            "owner_root",
            "status",
            "updated_at",
        ]
    )

    ledger_record = append_founder_ownership_ledger(
        founder_account=founder,
        seller_root=platform_user,
        buyer_root=buyer_root,
        transfer_type=(
            FounderOwnershipLedger
            .TRANSFER_TREASURY_RELEASE
        ),
        sale_price_credits=list_price,
        platform_fee_credits=0,
        seller_proceeds_credits=list_price,
        wallet_transaction_ids=[
            purchase_tx.pk,
        ],
        metadata_snapshot={
            "seller_username":
                platform_user.username,
            "buyer_username":
                buyer_root.username,
            "handle":
                founder.handle,
            "vending":
                True,
            "cart_item_id":
                item.pk,
            "budget_credits":
                hold.amount_credits,
            "refund_credits":
                refund_credits,
        },
    )

    from .affiliate_commissions import (
        record_original_founder_sale,
    )
    record_original_founder_sale(ledger_record)

    hold.status = (
        FounderVendingHold.STATUS_CONSUMED
    )

    hold.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    item.status = FounderCartItem.STATUS_PURCHASED

    item.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    gift_claim = None

    if item.purchase_mode == FounderCartItem.MODE_GIFT:
        gift_claim, gift_token = (
            _create_pending_founder_gift_claim(
                item=item,
                founder=founder,
                purchaser=buyer_root,
            )
        )

        if gift_token:
            transaction.on_commit(
                lambda claim_id=gift_claim.pk,
                raw_token=gift_token: (
                    _send_post_purchase_gift_email(
                        claim_id,
                        raw_token,
                    )
                )
            )

    if (
        item.purchase_mode
        != FounderCartItem.MODE_GIFT
        and item.sui_recipient_address
    ):
        transaction.on_commit(
            lambda item_id=item.pk: (
                _create_post_purchase_coin_draft(
                    item_id
                )
            )
        )

    return {
        "purchased": True,
        "already_purchased": False,
        "expired": False,
        "item": item,
        "hold": hold,
        "founder_account": founder,
        "buyer_root": buyer_root,
        "platform_wallet": platform_wallet,
        "sale_price_credits": list_price,
        "refund_credits": refund_credits,
        "wallet_transaction": purchase_tx,
        "ledger_record": ledger_record,
        "gift_claim": gift_claim,
    }
