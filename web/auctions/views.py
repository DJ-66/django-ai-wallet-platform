from django.utils.translation import gettext as _, override
import os
import json
import hashlib
import hmac
import random
import secrets
from businesses.models import BusinessListing
from decimal import Decimal
from .models import Hashtag, PostUnlock
from .hashtags import sync_post_hashtags
import qrcode
import requests
from .capabilities import PAYMENT_QR_CREDIT_THRESHOLD, meets_payment_qr_minimum
from .qr_utils import make_branded_referral_qr
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sites.shortcuts import get_current_site
from django.core.mail import EmailMessage, EmailMultiAlternatives, send_mail
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import models, transaction
from django.db.models import Case, IntegerField, Q, Sum, Value, When, Count, Exists, OuterRef
from django.http import JsonResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_POST, require_http_methods
from .fanz_search import search_fanz
from businesses.services import (
    process_business_referral_activation,
)
from .discovery_services import (
    get_discovery_events,
    get_discovery_metrics,
    get_live_discovery_auctions,
    get_live_hashtag_auctions,
    get_live_platform_auction_count,
    get_discovery_creators,
)
from .services import (
    close_auction,
    get_public_hashtag_posts,
    place_bid,
    prepare_auction_cards,
    send_digital_delivery_message,
    prepare_feed_posts,
    localize_notification_message,
    translate_direct_message_for_language,
)
from .utils import get_system_wallet
from .wallet_presentation import prepare_wallet_activity
from businesses.models import BusinessUpdate
from businesses.services import get_discovery_businesses
from .ai_memory import touch_ai_creator_memory
from .ai_services.ai_wallet import (
    charge_wallet_for_ai_creator_dm,
)
from datetime import timedelta
from .forms import (
    DirectMessageForm,
    FeedPostForm,
    FeedPostTranslationForm,
    SignUpForm,
    UserProfileForm,
    UserProfileTranslationForm,
    PlatformAccountForm,
    FounderFixedPriceListingForm,
)
from .models import (
    Event,
    FounderBid,
    FounderCartItem,
    FounderCreditHold,
    FounderVendingHold,
    FounderListing,
    FounderAccount,
    EconomyAsset,
    FounderOwnershipLedger,
    AuctionTranslation,
    DigitalItemTranslation,
    AICompanion,
    AIConversation,
    AIMessage,
    AICreatorMemory,
    AIFanMemoryNote,
    Auction,
    BidWallet,
    Conversation,
    DirectMessage,
    DiscoveryHub,
    DiscoveryHubTranslation,
    Fan,
    FavoriteAuction,
    FeedPost,
    ScheduledPublication,
    FeedPostTranslation,
    FeedPostMedia,
    NodeProfile,
    Notification,
    PostComment,
    PostLike,
    PostUnlock,
    UserProfile,
    UserProfileTranslation,
    WalletTransaction,
    NotificationSound,
)
from .founder_services import (
    place_founder_blind_bid,
    purchase_tienda_fixed_listing,
    purchase_p2p_fixed_listing,
    cancel_founder_listing,
    create_founder_listing,
    get_authoritative_root,
    is_protected_founder,
    is_protected_founder_handle,
)
from .founder_cart_services import (
    FounderCartError,
    cancel_founder_vending_reservation,
    create_founder_vending_reservation,
    purchase_founder_vending_reservation,
)
from .founder_valuation import get_founder_valuation
from .founder_valuation_i18n import (
    get_localized_valuation_presentation,
)

def hashtag_feed(request, tag_name):
    from .youtube_discovery import get_hashtag_browsing_posts
    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )
    hashtag = get_object_or_404(
        Hashtag,
        name=tag_name.lower()
    )

    post_queryset = get_hashtag_browsing_posts(hashtag)

    post_paginator = Paginator(
        post_queryset,
        25,
    )

    post_page = post_paginator.get_page(
        request.GET.get("post_page")
    )

    posts = prepare_feed_posts(
        post_page.object_list,
        language=language,
    )

    post_page.object_list = posts

    from .hashtag_intelligence import (
        auction_overlay, eligible_feed, fnr_cta,
    )

    intelligence_enabled = (
        getattr(settings, "HASHTAG_INTELLIGENCE_V1_ENABLED", False)
        and eligible_feed(hashtag.name)
    )

    auction_queryset = get_live_hashtag_auctions(
        hashtag,
        extra_matches=(
            auction_overlay(hashtag.name)
            if intelligence_enabled else None
        ),
    )

    auction_paginator = Paginator(
        auction_queryset,
        3 if intelligence_enabled else 24,
    )

    auction_page = auction_paginator.get_page(
        request.GET.get("auction_page")
    )

    auction_page.object_list = prepare_auction_cards(
        auction_page.object_list,
        request.user,
        language=language,
    )

    trending_hashtags = (
        Hashtag.objects
        .exclude(id=hashtag.id)
        .order_by("-usage_count", "name")[:10]
    )
    total_hashtags = Hashtag.objects.count()
    unlocked_post_ids = set()

    if request.user.is_authenticated:
        unlocked_post_ids = set(
            PostUnlock.objects.filter(user=request.user)
            .values_list("post_id", flat=True)
        )
    live_auction_count = get_live_platform_auction_count()

    return render(
        request,
        "auctions/hashtag_feed.html",
        {
            "hashtag": hashtag,
            "posts": posts,
            "post_page": post_page,
            "auction_page": auction_page,
            "hashtag_intelligence_enabled": intelligence_enabled,
            "hashtag_fnr_cta": (
                fnr_cta(hashtag.name, post_page.number, language)
                if intelligence_enabled else ""
            ),
            "trending_hashtags": trending_hashtags,
            "live_auction_count": live_auction_count,
            "total_hashtags": total_hashtags,
            "unlocked_post_ids": unlocked_post_ids,
            "language": language,
        }
    )

def get_featured_discovery_hubs(limit=6):
    return (
        DiscoveryHub.objects
        .filter(is_active=True)[:limit]
    )

def discovery_hub(request):
    hub = (
        DiscoveryHub.objects
        .filter(slug="discover-fanz", is_active=True)
        .first()
    )

    featured_hubs = get_featured_discovery_hubs()

    trending_hashtags = (
        Hashtag.objects
        .filter(usage_count__gt=0)
        .order_by("-usage_count", "name")[:20]
    )

    newest_hashtags = (
        Hashtag.objects
        .order_by("-created_at")[:20]
    )

    recent_posts = (
        FeedPost.objects
        .filter(
            is_public=True,
            is_paid=False,
            deleted_at__isnull=True,
        )
        .select_related("user")
        .prefetch_related("hashtags")
        .order_by("-created_at")[:20]
    )

    creators = (
        UserProfile.objects
        .select_related("user")
        .order_by("-created_at")[:20]
    )

    return render(
        request,
        "auctions/discovery_hub.html",
        {
            "hub": hub,
            "featured_hubs": featured_hubs,
            "trending_hashtags": trending_hashtags,
            "newest_hashtags": newest_hashtags,
            "recent_posts": recent_posts,
            "creators": creators,
        }
    )


def discovery_home(request):
    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    translations = (
        DiscoveryHubTranslation.objects
        .select_related("hub")
        .filter(
            language=language,
            is_active=True,
            hub__is_active=True,
        )
        .order_by("hub__sort_order", "title")
    )

    return render(
        request,
        "auctions/discovery_home.html",
        {
            "translations": translations,
            "language": language,
        }
    )

def discovery_hub_detail(request, slug):
    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    hub = (
        DiscoveryHub.objects
        .filter(slug=slug, is_active=True)
        .first()
    )

    if hub is None:
        raise Http404("Discovery Hub not found")

    translation = hub.get_translation(language)

    if translation is None:
        raise Http404("Discovery Hub translation not found")

    hashtag_name = hub.hashtag.lstrip("#").strip().lower()

    hashtag = (
        Hashtag.objects
        .filter(name=hashtag_name)
        .first()
    )

    if hashtag:
        posts = prepare_feed_posts(
            get_public_hashtag_posts(hashtag),
            language=language,
        )
    else:
        posts = []

    businesses = get_discovery_businesses(hub)
    events = get_discovery_events(hub)
    creators = get_discovery_creators(
        hub,
        language=language,
    )

    auction_queryset = get_live_discovery_auctions(hub)

    auction_paginator = Paginator(
        auction_queryset,
        24,
    )

    auction_page = auction_paginator.get_page(
        request.GET.get("auction_page")
    )

    auction_page.object_list = prepare_auction_cards(
        auction_page.object_list,
        request.user,
        language=language,
    )

    metrics = get_discovery_metrics(
        hub,
        hashtag=hashtag,
    )
    unlocked_post_ids = set()

    if request.user.is_authenticated:
        unlocked_post_ids = set(
            PostUnlock.objects.filter(
                user=request.user,
            ).values_list("post_id", flat=True)
        )

    template_key = translation.template_name or "default"
    template_name = f"auctions/discovery/{template_key}.html"

    return render(
        request,
        template_name,
        {
            "hub": hub,
            "translation": translation,
            "language": language,
            "hashtag": hashtag,
            "posts": posts,
            "unlocked_post_ids": unlocked_post_ids,
            "businesses": businesses,
            "events": events,
            "metrics": metrics,
            "auction_page": auction_page,
            "creators": creators,
        },
    )


def fanz_search(request):
    query = request.GET.get("q", "").strip()

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    result = search_fanz(
        query,
        viewer=request.user,
        language=language,
        limit_per_type=8,
    )

    return render(
        request,
        "auctions/fanz_search.html",
        {
            "search_query": query,
            "search_result": result,
            "search_results": result["results"],
            "search_groups": result["groups"],
        },
    )

def notification_sounds_json(request):
    sounds = {}

    for sound in NotificationSound.objects.filter(active=True):
        sounds[sound.sound_type] = sound.file.url

    return JsonResponse(sounds)



def latest_notification_check(request):
    if not request.user.is_authenticated:
        return JsonResponse({"latest_id": None, "sound_type": None})

    notification = (
        Notification.objects
        .filter(user=request.user)
        .order_by("-id")
        .first()
    )

    if not notification:
        return JsonResponse({"latest_id": None, "sound_type": None})

    language = request.GET.get(
        "lang",
        getattr(
            request,
            "LANGUAGE_CODE",
            "en",
        ),
    )

    language = (
        language or "en"
    ).lower().split("-")[0]

    text = (notification.message or "").lower()

    if "outbid" in text:
        sound_type = "social"
    elif (
        "winner" in text
        or "purchase complete" in text
        or "download link inside" in text
        or "tipped" in text
        or "credits" in text
        or "unlocked" in text
        or "premium" in text
        or "support means" in text
    ):
        sound_type = "cash"
    else:
        sound_type = "social"

    return JsonResponse({
        "latest_id": notification.id,
        "sound_type": sound_type,
        "message": localize_notification_message(
            notification,
            language=language,
        ),
    })


def ai_log(event, **kwargs):
    parts = [event]
    parts.extend(f"{k}={v}" for k, v in kwargs.items())
    print(" | ".join(parts), flush=True)

def send_auto_thank_you_dm(sender, recipient, event_type):
    if not sender or not recipient:
        return

    if sender == recipient:
        return

    username = recipient.username

    message_bank = {
        "like": [
            f"Thanks for the ❤️  @{username}! I 'm glad you're one of my Fanz",
            f"That means a lot @{username}. Thanks for liking my post! ⭐",
            f"You're awesome @{username}! Thanks for the support ❤️",
        ],
        "tip": [
            f"Thanks for the tip @{username}! I really appreciate the Love ❤️.",
            f"You're the best @{username}! Thank you for the credits 💰",
            f"Much appreciated @{username}! Your support means a lot. 👍",
        ],
        "unlock": [
            f"Thanks for unlocking my post @{username}! Hope you enjoy it 🔓",
            f"I appreciate the support @{username}. Enjoy the content! 💎",
            f"You Rock @{username}! Thanks for unlocking my post. 😎",
        ],
        "fan": [
            f"I love all my Fanz @{username}! We should chat ⭐",
            f"Welcome @{username}! You're in my circle of Fanz. 🤩",
            f"You're awesome @{username}! Thanks for joining my Fanz. 😆",
        ],
    }

    body = random.choice(message_bank.get(event_type, [
        f"Thanks @{username}! I really appreciate the ❤️."
    ]))

    conversation = Conversation.objects.filter(
        participants=sender
    ).filter(
        participants=recipient
    ).first()

    if not conversation:
        conversation = Conversation.objects.create()
        conversation.participants.add(sender, recipient)

    dm = DirectMessage.objects.create(
        conversation=conversation,
        sender=sender,
        body=body,
        is_read=False,
        generated_by_ai=False,
        message_type=DirectMessage.SYSTEM,
        original_language="en",
    )

    conversation.last_message_at = timezone.now()
    conversation.save(update_fields=["last_message_at"])

    Notification.objects.create(
        user=recipient,
        actor=sender,
        notification_type=Notification.MESSAGE,
        message=get_sender_reward_notification_title(
            sender=sender,
            recipient=recipient,
            event_type=event_type,
        ),
        metadata={
            "kind": "sender_reward",
            "event_type": event_type,
        },
    )

    if getattr(recipient.profile, "is_ai_influencer", False):
        ai_log("AI_DM_TRIGGER", recipient=f"@{recipient.username}", sender=f"@{sender.username}", message_id=dm.id)

def get_sender_reward_notification_title(sender, recipient, event_type):
    creator_username = sender.username
    fan_username = recipient.username

    title_bank = {
        "like": [
            f"@{creator_username}: Thanks for the ❤️, @{fan_username}",
            f"@{creator_username}: You made my day, @{fan_username} ✨",
            f"@{creator_username}: Love seeing you like my posts ❤️",
            f"@{creator_username}: Keep the love coming, @{fan_username} 🤩",
        ],

        "tip": [
            f"@{creator_username}: Thanks for the credits, @{fan_username} ❤️",
            f"@{creator_username}: You’re amazing, @{fan_username} 💎 We should Chat",
            f"@{creator_username}: Your support means a lot 💰",
            f"@{creator_username}: That was sweet of you, @{fan_username} 🧁",
        ],

        "unlock": [
            f"@{creator_username}: Thanks for unlocking my post 🔓",
            f"@{creator_username}: Hope you enjoy it, @{fan_username}",
            f"@{creator_username}: You picked a good one 😉",
            f"@{creator_username}: Enjoy the exclusive content 🔥",
        ],

        "fan": [
            f"@{creator_username}: Welcome to my Fanz ⭐",
            f"@{creator_username}: Glad you're here, @{fan_username} 😎",
            f"@{creator_username}: Thanks for joining my Fanz ❤️",
        ],
    }

    return random.choice(
        title_bank.get(
            event_type,
            [f"@{creator_username}: Thanks @{fan_username} 💜"]
        )
    )



def generate_referral_code():
    return secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:10]

def auction_list(request):
    now = timezone.now()

    expired_auctions = Auction.objects.filter(
        status="live",
        ends_at__lte=now
    )

    for auction in expired_auctions:
        try:
            close_auction(auction.id)
        except Exception:
            pass

    auctions = Auction.objects.filter(
        status="live"
    ).order_by("ends_at")

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    auctions = prepare_auction_cards(
        auctions,
        request.user,
        now=now,
        language=language,
    )

    return render(request, "auction_list.html", {
        "auctions": auctions,
        "language": language,
    })

def auction_detail(request, auction_id):
    auction = get_object_or_404(Auction, id=auction_id)
    last_bid = auction.bids.order_by("-created_at").first()

    is_high_bidder = (
        request.user.is_authenticated
        and last_bid is not None
        and last_bid.user_id == request.user.id
)

    if auction.status == "live" and timezone.now() >= auction.ends_at:
        try:
            close_auction(auction.id)
            auction.refresh_from_db()
        except Exception as e:
            messages.error(request, str(e))

    wallet = None

    buy_now_price = auction.current_price + Decimal("25.00")

    is_favorited = False

    if request.user.is_authenticated:
        wallet, created = BidWallet.objects.get_or_create(user=request.user)

        is_favorited = FavoriteAuction.objects.filter(
           user=request.user,
           auction=auction
        ).exists()

    seconds_remaining = max(
    0,
    int((auction.ends_at - timezone.now()).total_seconds())
    )

    hero_media = auction.hero_media()
    gallery_media = auction.gallery_media()
    active_video = auction.active_video()

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    language = str(language).lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    digital_item_translation = (
        DigitalItemTranslation.objects
        .filter(
            digital_item=auction.digital_item,
            language=language,
        )
        .first()
    )

    digital_item_title = auction.digital_item.title
    digital_item_description = auction.digital_item.description
    digital_item_file = auction.digital_item.file
    digital_item_delivery_url = auction.digital_item.delivery_url

    if digital_item_translation:
        if digital_item_translation.title:
            digital_item_title = digital_item_translation.title

        if digital_item_translation.description:
            digital_item_description = digital_item_translation.description

        if digital_item_translation.file:
            digital_item_file = digital_item_translation.file

        if digital_item_translation.delivery_url:
            digital_item_delivery_url = (
                digital_item_translation.delivery_url
            )

    auction_translation = (
        AuctionTranslation.objects
        .filter(
            auction=auction,
            language=language,
        )
        .first()
    )

    auction_title = auction.title
    auction_description = ""
    localized_hero_image = None

    if auction_translation:
        if auction_translation.title:
            auction_title = auction_translation.title

        if auction_translation.description:
            auction_description = auction_translation.description

        if (
            auction_translation.use_language_hero
            and auction_translation.hero_image
        ):
            localized_hero_image = auction_translation.hero_image

    return render(request, "auction_detail.html", {
        "auction": auction,
        "wallet": wallet,
        "seconds_remaining": seconds_remaining,
        "is_high_bidder": is_high_bidder,
        "is_favorited": is_favorited,
        "buy_now_price": buy_now_price,
        "hero_media": hero_media,
        "gallery_media": gallery_media,
        "active_video": active_video,
        "language": language,
        "auction_translation": auction_translation,
        "auction_title": auction_title,
        "auction_description": auction_description,
        "localized_hero_image": localized_hero_image,
        "digital_item_translation": digital_item_translation,
        "digital_item_title": digital_item_title,
        "digital_item_description": digital_item_description,
        "digital_item_file": digital_item_file,
        "digital_item_delivery_url": digital_item_delivery_url,

    })


def ensure_api_key(node):
    if not node.api_key:
        node.api_key = NodeProfile.generate_api_key()
        node.save(update_fields=["api_key"])


def feed_home(request):
    from .community_feed import build_community_page
    from .event_visibility import public_event_visibility_q
    from .feed_submission_fingerprint import fingerprint_feed_submission
    from .feed_submission_services import (
        FeedSubmissionRejected,
        find_completed_submission,
        publish_once,
        validate_submission_identity,
    )

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )
    language = str(language or "en").lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("login")

        submission_token = request.POST.get(
            "submission_token", ""
        )

        submission_fingerprint = None
        submission_error = None

        try:
            submission_fingerprint = fingerprint_feed_submission(
                request.POST,
                request.FILES,
            )

            validate_submission_identity(
                token=submission_token,
                fingerprint=submission_fingerprint,
            )
        except FeedSubmissionRejected as exc:
            submission_error = str(exc.messages[0])
        except (OSError, ValueError):
            submission_error = (
                "Unable to verify this submission. Please try again."
            )

        if submission_error is None:
            from django import forms as django_forms

            promotion_requested = django_forms.BooleanField(
                required=False,
            ).clean(
                request.POST.get("alltags_requested")
            )

            if (
                promotion_requested
                and request.POST.get("alltags_confirmed") != "yes"
            ):
                submission_error = (
                    "Confirm the 20 FANZ Credit promotion "
                    "before publishing."
                )

        if submission_error is None:
            try:
                existing_result = find_completed_submission(
                    token=submission_token,
                    fingerprint=submission_fingerprint,
                    creator=request.user,
                )
            except FeedSubmissionRejected as exc:
                submission_error = str(exc.messages[0])
            else:
                if existing_result is not None:
                    post, outcome = existing_result

                    if outcome:
                        if outcome.startswith("Promotion Successful"):
                            messages.success(request, outcome)
                        else:
                            messages.warning(request, outcome)

                    return redirect("feed_home")

        form = FeedPostForm(
            request.POST,
            request.FILES,
            current_username=request.user.username,
            enforce_manual_hashtag_limit=True,
        )

        if submission_error:
            form.add_error(None, submission_error)

        if (
            form.is_valid()
            and form.cleaned_data.get("alltags_requested")
            and request.POST.get("alltags_confirmed") != "yes"
        ):
            form.add_error(
                "alltags_requested",
                "Confirm the 20 FANZ Credit promotion before publishing.",
            )

        if form.is_valid():
            requested = bool(
                form.cleaned_data.get("alltags_requested")
            )

            try:
                post, outcome = publish_once(
                    token=submission_token,
                    fingerprint=submission_fingerprint,
                    creator=request.user,
                    form=form,
                    alltags=requested,
                )
            except Exception:
                form.add_error(
                    None,
                    "Publishing failed. Please try again.",
                )
            else:
                if outcome:
                    if outcome.startswith("Promotion Successful"):
                        messages.success(request, outcome)
                    else:
                        messages.warning(request, outcome)

                return redirect("feed_home")


            
    else:
        form = FeedPostForm()

    community_cutoff = (
        timezone.now()
        - timedelta(days=4)
    )

    posts = (
        FeedPost.objects
        .filter(
            Q(
                is_public=True,
                is_paid=False,
                created_at__gte=community_cutoff,
            )
            |
            Q(
                is_pinned=True,
                user__username__iexact="DJ",
                is_public=True,
                is_paid=False,
                deleted_at__isnull=True,
            )
        )


        .annotate(
            community_pin_rank=Case(
                When(
                    is_pinned=True,
                    user__username__iexact="DJ",
                    then=Value(1),
                ),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by(
            "-community_pin_rank",
            "-created_at"
        )
    )

    business_updates = (
        BusinessUpdate.objects
        .select_related(
            "business",
            "author",
        )
        .filter(
            is_published=True,
            business__is_active=True,
            scheduled_for__gte=community_cutoff,
            scheduled_for__lte=timezone.now(),
        )
    )
    
    now = timezone.now()
    event_window_end = now + timedelta(hours=24)

    events = (
        Event.objects
        .select_related(
            "creator",
            "business",
        )
        .filter(
            public_event_visibility_q(now)
        )
    )

    if request.user.is_authenticated:
        unlocked_post_ids = PostUnlock.objects.filter(
            user=request.user
        ).values_list("post_id", flat=True)

        recent_notifications = Notification.objects.filter(
            user=request.user
        ).order_by("-created_at")[:5]
    else:
        unlocked_post_ids = []
        recent_notifications = []

    feed_items, feed_next_cursor, feed_has_cursor = build_community_page(
        posts,
        business_updates,
        events,
        language=language,
        cursor=request.GET.get("cursor") if request.method == "GET" else None,
    )
    posts = [item["object"] for item in feed_items if item["item_type"] == "post"]

    import uuid

    if request.method == "POST":
        submission_token = request.POST.get("submission_token", "")
    else:
        submission_token = str(uuid.uuid4())

    with override(language):
        return render(request, "auctions/feed_home.html", {
            "submission_token": submission_token,
            "form": form,
            "posts": posts,
            "feed_items": feed_items,
            "feed_next_cursor": feed_next_cursor,
            "feed_has_cursor": feed_has_cursor,
            "unlocked_post_ids": unlocked_post_ids,
            "recent_notifications": recent_notifications,
            "language": language,

        })

@login_required
def list_founder_p2p_fixed(request, founder_id):
    founder = get_object_or_404(
        FounderAccount.objects.select_related(
            "owner_root"
        ),
        pk=founder_id,
    )

    seller_root = get_authoritative_root(
        request.user
    )

    if founder.owner_root_id != seller_root.pk:
        raise Http404("Not found")

    active_listing = (
        FounderListing.objects
        .filter(
            founder_account=founder,
            listing_source=FounderListing.SOURCE_P2P,
            status=FounderListing.STATUS_ACTIVE,
        )
        .first()
    )

    if active_listing is not None:
        messages.info(
            request,
            _(
                "@%(handle)s already has an active "
                "P2P listing."
            ) % {
                "handle": founder.handle,
            },
        )

        return redirect(
            "platform_accounts_dashboard"
        )

    if request.method == "POST":
        form = FounderFixedPriceListingForm(
            request.POST
        )

        if form.is_valid():
            try:
                listing = create_founder_listing(
                    founder_account=founder,
                    seller=request.user,
                    sale_type=FounderListing.SALE_FIXED,
                    fixed_price_credits=(
                        form.cleaned_data[
                            "fixed_price_credits"
                        ]
                    ),
                )

            except ValidationError as exc:
                form.add_error(
                    None,
                    (
                        exc.messages[0]
                        if getattr(
                            exc,
                            "messages",
                            None,
                        )
                        else str(exc)
                    ),
                )

            else:
                messages.success(
                    request,
                    _(
                        "@%(handle)s listed for "
                        "%(price)s FANZ credits."
                    ) % {
                        "handle": founder.handle,
                        "price":
                            f"{listing.fixed_price_credits:,}",
                    },
                )

                return redirect(
                    "founder_tienda"
                )

    else:
        form = FounderFixedPriceListingForm()

    return render(
        request,
        "auctions/list_founder_p2p_fixed.html",
        {
            "founder": founder,
            "form": form,
        },
    )


@login_required
def cancel_founder_p2p_listing(request, listing_id):
    listing = get_object_or_404(
        FounderListing.objects.select_related(
            "founder_account",
            "seller_root",
        ),
        pk=listing_id,
    )

    handle = listing.founder_account.handle

    if request.method != "POST":
        return redirect(
            "founder_knowledge",
            handle=handle,
        )

    try:
        cancel_founder_listing(
            listing=listing,
            requester=request.user,
        )

        messages.success(
            request,
            _(
                "Founder listing for @%(handle)s was cancelled."
            ) % {
                "handle": handle,
            },
        )

    except Exception as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect(
        "founder_knowledge",
        handle=handle,
    )


@login_required
def bid_founder_p2p_blind_listing(request, listing_id):
    listing = get_object_or_404(
        FounderListing.objects.select_related(
            "founder_account",
        ),
        pk=listing_id,
    )

    handle = listing.founder_account.handle

    if request.method != "POST":
        return redirect(
            "founder_knowledge",
            handle=handle,
        )

    try:
        amount = int(
            request.POST.get("amount_credits", 0)
        )
    except (TypeError, ValueError):
        messages.error(
            request,
            _("Invalid Founder offer amount."),
        )
        return redirect(
            "founder_knowledge",
            handle=handle,
        )

    try:
        result = place_founder_blind_bid(
            listing=listing,
            bidder=request.user,
            amount_credits=amount,
        )

        messages.success(
            request,
            _(
                "💰 Funded offer of %(credits)s credits "
                "placed on @%(handle)s."
            ) % {
                "credits": result["bid"].amount_credits,
                "handle": handle,
            },
        )

    except Exception as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect(
        "founder_knowledge",
        handle=handle,
    )


@login_required
def bid_view(request, auction_id):
    auction = get_object_or_404(Auction, id=auction_id)

    try:
        place_bid(auction.id, request.user)
        messages.success(request, "Bid placed!")
    except Exception as e:
        messages.error(request, str(e))

    return redirect("auction_detail", auction_id=auction.id)


@login_required
def wallet_view(request):
    wallet, _ = BidWallet.objects.get_or_create(user=request.user)

    transactions = WalletTransaction.objects.filter(
        Q(sender=wallet) | Q(receiver=wallet)
    ).select_related(
        "sender__user", "receiver__user"
    ).order_by("-created_at")[:10]

    transactions = [
        prepare_wallet_activity(tx, wallet)
        for tx in transactions
    ]

    reserved_credits = (
        FounderCreditHold.objects.filter(
            wallet=wallet,
            status=FounderCreditHold.STATUS_HELD,
        ).aggregate(total=Sum("amount_credits"))["total"] or 0
    ) + (
        FounderVendingHold.objects.filter(
            wallet=wallet,
            status=FounderVendingHold.STATUS_HELD,
        ).aggregate(total=Sum("amount_credits"))["total"] or 0
    )

    from .affiliate_presentation import wallet_affiliate_summary

    affiliate_summary = wallet_affiliate_summary(request.user)

    return render(request, "auctions/wallet.html", {
        "affiliate_summary": affiliate_summary,
        "wallet": wallet,
        "transactions": transactions,
        "available_credits": wallet.credits,
        "reserved_credits": reserved_credits,
    })


    return redirect("auction_detail", auction_id=auction.id)

class _SignupActivationEmailError(RuntimeError):
    """The signup activation email was not accepted."""


def send_activation_email(request, user):
    current_site = get_current_site(request)

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    language = str(language).lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    with override(language):
        subject = _(
            "🎉 Welcome to FANZ — Claim Your 50 FREE Credits"
        )

        html_content = render_to_string(
            "auctions/account_activation_email.html",
            {
                "user": user,
                "domain": current_site.domain,
                "uid": urlsafe_base64_encode(
                    force_bytes(user.pk)
                ),
                "token": default_token_generator.make_token(user),
                "protocol": (
                    "https"
                    if request.is_secure()
                    else "http"
                ),
                "language": language,
            },
        )

    text_content = strip_tags(html_content)

    email = EmailMultiAlternatives(
        subject,
        text_content,
        to=[user.email],
    )

    email.attach_alternative(
        html_content,
        "text/html",
    )

    return email.send()

def signup_view(request):
    ref_code = request.GET.get("ref")
    referral_business_slug = request.GET.get("business")

    if ref_code:
        request.session["referral_code"] = ref_code

    if referral_business_slug:
        request.session[
            "referral_business_slug"
        ] = referral_business_slug

    if request.method == "POST":
        form = SignUpForm(request.POST)

        if form.is_valid():
            gift_email = (
                request.session.get(
                    "founder_gift_claim_email"
                )
                or ""
            ).strip().lower()

            submitted_email = (
                form.cleaned_data.get(
                    "email",
                    "",
                )
                or ""
            ).strip().lower()

            if (
                gift_email
                and submitted_email
                != gift_email
            ):
                form.add_error(
                    "email",
                    (
                        "Use the email address "
                        "that received the Founder gift."
                    ),
                )

                return render(
                    request,
                    "account/signup.html",
                    {
                        "form": form,
                    },
                )

            import logging
            from django.db import transaction

            try:
                with transaction.atomic():
                    user = form.save(commit=False)
                    user.set_password(
                        form.cleaned_data["password"]
                    )
                    user.is_active = False
                    user.save()

                    NodeProfile.objects.get_or_create(
                        user=user
                    )

                    wallet, _wallet_created = BidWallet.objects.get_or_create(
                        user=user
                    )

                    ref_code = (
                        request.session.get(
                            "referral_code",
                            None,
                        )
                        or request.GET.get("ref")
                    )

                    referral_business_slug = (
                        request.session.get(
                            "referral_business_slug",
                            None,
                        )
                        or request.GET.get("business")
                    )

                    if ref_code:
                        referrer_wallet = (
                            BidWallet.objects
                            .select_related("user")
                            .filter(
                                referral_code=ref_code
                            )
                            .first()
                        )

                        if (
                            referrer_wallet
                            and referrer_wallet.user != user
                            and wallet.referred_by is None
                        ):
                            wallet.referred_by = (
                                referrer_wallet.user
                            )

                            referrer_node = (
                                NodeProfile.objects.filter(
                                    user=referrer_wallet.user
                                ).first()
                            )

                            if referrer_node:
                                wallet.source_node = (
                                    referrer_node
                                )

                            update_fields = [
                                "referred_by",
                                "source_node",
                            ]

                            if referral_business_slug:
                                referral_business = (
                                    BusinessListing.objects.filter(
                                        slug=referral_business_slug,
                                        owner=referrer_wallet.user,
                                        is_active=True,
                                    ).first()
                                )

                                if referral_business:
                                    wallet.pending_referral_business = (
                                        referral_business
                                    )
                                    update_fields.append(
                                        "pending_referral_business"
                                    )

                            wallet.save(
                                update_fields=update_fields
                            )

                    try:
                        accepted = send_activation_email(
                            request,
                            user,
                        )
                    except Exception as exc:
                        raise _SignupActivationEmailError(
                            type(exc).__name__
                        ) from exc

                    if accepted != 1:
                        raise _SignupActivationEmailError(
                            "backend did not accept email"
                        )

            except _SignupActivationEmailError as exc:
                from django.utils.translation import gettext
                from django.utils.translation import gettext
                logging.getLogger(__name__).warning(
                    "Signup activation email not accepted: %s",
                    exc.args[0],
                )

                form.add_error(
                    "email",
                    gettext(
                        "We could not send your activation email. "
                        "Please try again."
                    ),
                )

                return render(
                    request,
                    "account/signup.html",
                    {"form": form},
                )

            request.session.pop("referral_code", None)
            request.session.pop("referral_business_slug", None)

            return render(
                request,
                "signup_check_email.html",
                {
                    "email": user.email,
                },
            )

    else:
        gift_email = (
            request.session.get(
                "founder_gift_claim_email"
            )
            or ""
        ).strip()

        form = SignUpForm(
            initial={
                "email": gift_email,
            }
            if gift_email
            else None
        )

    return render(
        request,
        "account/signup.html",
        {
            "form": form,
        },
    )

@transaction.atomic
def activate_view(request, uidb64, token):
    try:
        uid = force_str(
            urlsafe_base64_decode(uidb64)
        )
        user = User.objects.select_for_update(
            no_key=True,
        ).get(pk=uid)
    except Exception:
        user = None

    if user is not None and user.is_active:
        current_user = getattr(request, "user", None)

        if (
            getattr(current_user, "is_authenticated", False)
            and current_user.pk == user.pk
        ):
            messages.success(
                request,
                "✅ Your FANZ account is already active.",
            )
            return redirect("auction_list")

        return render(
            request,
            "activation_invalid.html",
        )

    if (
        user is not None
        and default_token_generator.check_token(
            user,
            token,
        )
    ):
        # ---------------------------------------------------
        # ACTIVATE ACCOUNT
        # ---------------------------------------------------
        user.is_active = True
        user.save(update_fields=["is_active"])

        from .signup_rewards import grant_signup_wallet_rewards

        wallet, _ = grant_signup_wallet_rewards(
            user=user,
            code_factory=generate_referral_code,
            signup_reference="Signup activation bonus",
            referral_reference=f"Referral bonus for {user.username}",
        )

        process_business_referral_activation(
            user=user,
            wallet=wallet,
        )

        from .wallet_provisioning import ensure_wallet_qrs

        ensure_wallet_qrs(wallet)

        # ---------------------------------------------------
        # SESSION CLEANUP
        # ---------------------------------------------------
        request.session.pop(
            "referral_code",
            None,
        )

        request.session.pop(
            "referral_business_slug",
            None,
        )

        # ---------------------------------------------------
        # LOGIN AND REDIRECT
        # ---------------------------------------------------
        login(
            request,
            user,
            backend=(
                "django.contrib.auth.backends."
                "ModelBackend"
            ),
        )

        messages.success(
            request,
            "🎉 Account activated successfully!",
        )

        gift_token = (
            request.session.get(
                "founder_gift_claim_token"
            )
            or ""
        ).strip()

        if gift_token:
            return redirect(
                "founder_gift_claim",
                token=gift_token,
            )

        return redirect("auction_list")

    return render(
        request,
        "activation_invalid.html",
    )

@login_required
def pay_user(request, wallet_code):
    target_wallet = get_object_or_404(BidWallet, wallet_code=wallet_code)
    sender_wallet = get_object_or_404(BidWallet, user=request.user)

    target_user = target_wallet.user
    target_profile = getattr(target_user, "profile", None)

    if request.method == "POST":
        amount = int(request.POST.get("amount", 0))

        # ❌ VALIDATION
        if target_wallet.user == request.user:
            messages.error(request, "❌ You cannot send credits to yourself.")
            return redirect(request.path)

        if amount <= 0:
            messages.error(request, "❌ Invalid amount.")
            return redirect(request.path)

        if sender_wallet.credits < amount:
            messages.error(request, "❌ Not enough credits.")
            return redirect(request.path)

        # ✅ CONFIRM STEP
        if request.POST.get("confirm") != "yes":
            return render(request, "wallet/confirm_transfer.html", {
                "target_wallet": target_wallet,
                "amount": amount
            })

        # ✅ EXECUTE TRANSFER
        sender_wallet.credits -= amount
        target_wallet.credits += amount

        sender_wallet.save(update_fields=["credits"])
        target_wallet.save(update_fields=["credits"])

        WalletTransaction.objects.create(
            sender=sender_wallet,
            receiver=target_wallet,
            amount=amount,
            transaction_type="tip",
            reference=None,
        )
        
        
        Notification.objects.create(
            user=target_wallet.user,
            actor=request.user,
            notification_type=Notification.TIP,
            message=f"💰 {request.user.username} sent you {amount} credits.",
            metadata={
                "action": "sent",
                "amount": amount,
            },
        )
        
        messages.success(request, "✅ Transfer successful!")

        return redirect("public_profile", username=target_user.username)
        
        recent_notifications = []

        if request.user.is_authenticated:
            recent_notifications = Notification.objects.filter(
                user=request.user,
                is_read=False
            )[:5]

    return render(request, "wallet/pay.html", {
        "target_wallet": target_wallet,
        "target_user": target_user,
        "target_profile": target_profile,
        
    })

def _protected_founder_notice(request):
    language = (getattr(request, "LANGUAGE_CODE", None) or "en").split("-")[0]
    return {
        "es": "Esta propiedad FANZ está protegida y no está a la venta. No envíes otro pago. Los pagos existentes requieren revisión por el equipo de soporte.",
        "pt": "Esta propriedade FANZ está protegida e não está à venda. Não envie outro pagamento. Pagamentos existentes precisam de revisão pela equipe de suporte.",
    }.get(language, "This FANZ property is protected and is not for sale. Do not send another payment. Existing payments require support review.")


@login_required
def confirm_founder_tienda_purchase(request, listing_id):
    listing = get_object_or_404(
        FounderListing.objects.select_related(
            "founder_account",
            "seller_root",
        ),
        pk=listing_id,
        listing_source=FounderListing.SOURCE_TIENDA,
        status=FounderListing.STATUS_ACTIVE,
        sale_type=FounderListing.SALE_FIXED,
    )

    wallet, _ = BidWallet.objects.get_or_create(
        user=request.user
    )

    price = int(listing.fixed_price_credits or 0)

    balance_after = wallet.credits - price
    can_afford = wallet.credits >= price

    return render(
        request,
        "auctions/founder_purchase_confirm.html",
        {
            "listing": listing,
            "protected_founder_checkout": is_protected_founder(listing.founder_account),
            "protected_founder_notice": _protected_founder_notice(request),
            "wallet": wallet,
            "price": price,
            "balance_after": balance_after,
            "can_afford": can_afford,
        },
    )

@login_required
def confirm_founder_p2p_purchase(
    request,
    listing_id,
):
    from .models import PaymentIntent

    from .payment_policy import (
        CONTEXT_FOUNDER_P2P,
        allowed_payment_methods,
        seller_is_platform,
    )

    listing = get_object_or_404(
        FounderListing.objects.select_related(
            "founder_account",
            "seller_root",
        ),
        pk=listing_id,
        listing_source=FounderListing.SOURCE_P2P,
        sale_type=FounderListing.SALE_FIXED,
    )
    if (
        listing.status != FounderListing.STATUS_ACTIVE
        and not is_protected_founder(listing.founder_account)
    ):
        raise Http404

    wallet, _ = BidWallet.objects.get_or_create(
        user=request.user
    )

    price = int(
        listing.fixed_price_credits or 0
    )

    authorized_seller = seller_is_platform(
        listing.seller_root
    )

    payment_methods = allowed_payment_methods(
        context=CONTEXT_FOUNDER_P2P,
        seller_is_platform=authorized_seller,
    )

    balance_after = (
        wallet.credits - price
    )

    can_afford = (
        wallet.credits >= price
    )

    sui_checkout = None

    sui_payment_intent_id = (
        request.GET.get(
            "sui_payment_intent"
        )
    )

    if sui_payment_intent_id:
        try:
            sui_intent = (
                PaymentIntent.objects
                .get(
                    pk=sui_payment_intent_id,
                    user=request.user,
                    purpose="founder_purchase",
                    settlement_source=(
                        PaymentIntent.SETTLEMENT_SUI
                    ),
                    metadata__purchase_channel="p2p",
                    metadata__founder_listing_id=(
                        listing.pk
                    ),
                    metadata__payment_method="sui",
                )
            )

            sui_metadata = (
                sui_intent.metadata or {}
            )

            sui_checkout = {
                "payment_intent_id":
                    sui_intent.pk,
                "amount_sui":
                    sui_metadata.get(
                        "sui_amount",
                        "",
                    ),
                "required_mist":
                    sui_metadata.get(
                        "sui_required_mist",
                        "",
                    ),
                "recipient_address":
                    sui_metadata.get(
                        "sui_payment_address",
                        "",
                    ),
                "sui_usd_price":
                    sui_metadata.get(
                        "sui_usd_price",
                        "",
                    ),
                "quote_expires_at":
                    sui_metadata.get(
                        "sui_quote_expires_at",
                        "",
                    ),
            }

        except (
            PaymentIntent.DoesNotExist,
            ValueError,
            TypeError,
        ):
            sui_checkout = None

    return render(
        request,
        "auctions/founder_purchase_confirm.html",
        {
            "listing": listing,
            "protected_founder_checkout": is_protected_founder(listing.founder_account),
            "protected_founder_notice": _protected_founder_notice(request),
            "wallet": wallet,
            "price": price,
            "balance_after": balance_after,
            "can_afford": can_afford,
            "payment_methods": payment_methods,
            "seller_is_platform":
                authorized_seller,
            "is_p2p_checkout": True,
            "sui_checkout": sui_checkout,
        },
    )


@login_required
@require_POST
def refresh_founder_p2p_sui_quote(
    request,
    listing_id,
):
    from .models import PaymentIntent

    from .p2p_payment_services import (
        P2PPaymentError,
        refresh_p2p_sui_quote,
    )

    listing = get_object_or_404(
        FounderListing,
        pk=listing_id,
        listing_source=FounderListing.SOURCE_P2P,
        status=FounderListing.STATUS_ACTIVE,
        sale_type=FounderListing.SALE_FIXED,
    )

    payment_intent_id = (
        request.POST.get(
            "payment_intent_id"
        )
    )

    try:
        intent = (
            PaymentIntent.objects
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="founder_purchase",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
                metadata__purchase_channel="p2p",
                metadata__founder_listing_id=(
                    listing.pk
                ),
                metadata__payment_method="sui",
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "SUI payment checkout was not found.",
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )

    try:
        intent, _ = refresh_p2p_sui_quote(
            payment_intent_id=intent.pk,
        )
    except P2PPaymentError as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(
            (
                f"{reverse('confirm_founder_p2p_purchase', kwargs={'listing_id': listing.pk})}"
                f"?sui_payment_intent={intent.pk}"
            )
        )

    messages.success(
        request,
        "A new SUI payment quote is ready.",
    )

    return redirect(
        (
            f"{reverse('confirm_founder_p2p_purchase', kwargs={'listing_id': listing.pk})}"
            f"?sui_payment_intent={intent.pk}"
        )
    )


@login_required
@require_POST
def verify_founder_p2p_sui_payment(
    request,
    listing_id,
):
    from .models import PaymentIntent

    from .p2p_payment_services import (
        P2PPaymentError,
        settle_p2p_sui_payment,
    )

    listing = get_object_or_404(
        FounderListing,
        pk=listing_id,
        listing_source=FounderListing.SOURCE_P2P,
        sale_type=FounderListing.SALE_FIXED,
    )
    if (
        listing.status != FounderListing.STATUS_ACTIVE
        and not is_protected_founder(listing.founder_account)
    ):
        raise Http404

    payment_intent_id = (
        request.POST.get(
            "payment_intent_id"
        )
    )

    tx_digest = str(
        request.POST.get(
            "tx_digest",
            "",
        )
    ).strip()

    try:
        intent = (
            PaymentIntent.objects
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="founder_purchase",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
                metadata__purchase_channel="p2p",
                metadata__founder_listing_id=(
                    listing.pk
                ),
                metadata__payment_method="sui",
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "SUI payment checkout was not found.",
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )

    try:
        intent, settled_now = (
            settle_p2p_sui_payment(
                payment_intent_id=intent.pk,
                tx_digest=tx_digest,
            )
        )
    except P2PPaymentError as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(
            (
                f"{reverse('confirm_founder_p2p_purchase', kwargs={'listing_id': listing.pk})}"
                f"?sui_payment_intent={intent.pk}"
            )
        )

    if is_protected_founder(listing.founder_account):
        messages.warning(request, _protected_founder_notice(request))
    elif settled_now:
        messages.success(
            request,
            "SUI payment verified. "
            "Your Founder purchase is settling.",
        )
    else:
        messages.info(
            request,
            "This SUI payment was already verified.",
        )

    return redirect(
        "confirm_founder_p2p_purchase",
        listing_id=listing.pk,
    )


@login_required
def founder_knowledge(request, handle):
    founder_account = get_object_or_404(
        FounderAccount.objects.select_related(
            "current_account",
            "owner_root",
        ),
        handle__iexact=handle,
    )

    creator_coin = (
        EconomyAsset.objects
        .filter(
            founder_account=founder_account,
        )
        .first()
    )

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    valuation = get_founder_valuation(
        founder_account
    )

    valuation_presentation = (
        get_localized_valuation_presentation(
            valuation,
            language,
        )
    )
    active_listing = valuation[
        "market"
    ]["active_listing"]
    viewer_is_seller = False
    active_listing_has_bids = False

    if active_listing:
        if request.user.is_authenticated:
            viewer_root = get_authoritative_root(
                request.user
            )

            seller_root = get_authoritative_root(
                active_listing.seller_root
            )

            viewer_is_seller = (
                viewer_root.pk == seller_root.pk
            )

        if (
            active_listing.sale_type
            == FounderListing.SALE_BLIND
        ):
            active_listing_has_bids = (
                FounderBid.objects
                .filter(
                    listing=active_listing,
                    status=FounderBid.STATUS_ACTIVE,
                )
                .exists()
            )

    market_url = None
    market_action = None

    
    if active_listing:
        if (
            active_listing.listing_source
            == FounderListing.SOURCE_TIENDA
        ):
            if (
                active_listing.sale_type
                == FounderListing.SALE_FIXED
            ):
                market_url = reverse(
                    "confirm_founder_tienda_purchase",
                    kwargs={
                        "listing_id": active_listing.pk,
                    },
                )
                market_action = "buy"

            elif (
                active_listing.sale_type
                == FounderListing.SALE_BLIND
            ):
                market_url = reverse(
                    "founder_tienda",
                )
                market_action = "offer"

        elif (
            active_listing.listing_source
            == FounderListing.SOURCE_P2P
        ):
            if (
                active_listing.sale_type
                == FounderListing.SALE_FIXED
            ):
                market_url = reverse(
                    "confirm_founder_p2p_purchase",
                    kwargs={
                        "listing_id":
                            active_listing.pk,
                    },
                )
                market_action = "buy"

            else:
                market_action = "p2p"

    ownership_history = (
        FounderOwnershipLedger.objects
        .filter(
            founder_account=founder_account,
        )
        .select_related(
            "seller_root",
            "buyer_root",
        )
        .order_by("-sequence")
    )

    return render(
        request,
        "auctions/founder_knowledge.html",
        {
            "founder_account": founder_account,
            "creator_coin": creator_coin,
            "valuation": valuation,
            "valuation_presentation": (
                valuation_presentation
            ),
            "ownership_history": ownership_history,
            "active_listing": active_listing,
            "market_url": market_url,
            "market_action": market_action,
            "viewer_is_seller": viewer_is_seller,
            "active_listing_has_bids": active_listing_has_bids,
        },
    )



def founder_gift_claim(request, token):
    from .founder_gift_services import (
        FounderGiftError,
        claim_founder_gift,
        get_founder_gift_claim,
    )

    try:
        claim = get_founder_gift_claim(
            raw_token=token
        )
    except FounderGiftError as exc:
        return render(
            request,
            "auctions/founder_gift_claim.html",
            {
                "claim_error": str(exc),
            },
            status=400,
        )

    # Preserve gift context across signup + activation.
    request.session[
        "founder_gift_claim_token"
    ] = token

    request.session[
        "founder_gift_claim_email"
    ] = claim.recipient_email

    account_email = ""

    if request.user.is_authenticated:
        account_email = (
            request.user.email or ""
        ).strip().lower()

    recipient_email = (
        claim.recipient_email or ""
    ).strip().lower()

    email_matches = bool(
        request.user.is_authenticated
        and account_email
        and account_email == recipient_email
    )

    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect(
                f"{reverse('login')}"
                f"?next={request.path}"
            )

        if not email_matches:
            messages.error(
                request,
                "This gift was sent to a different "
                "email address.",
            )

            return redirect(
                "founder_gift_claim",
                token=token,
            )

        sui_address = (
            request.POST.get(
                "sui_recipient_address"
            )
            or ""
        ).strip()

        try:
            result = claim_founder_gift(
                raw_token=token,
                recipient_user=request.user,
                sui_recipient_address=sui_address,
            )
        except FounderGiftError as exc:
            messages.error(
                request,
                str(exc),
            )

            return redirect(
                "founder_gift_claim",
                token=token,
            )

        request.session.pop(
            "founder_gift_claim_token",
            None,
        )

        request.session.pop(
            "founder_gift_claim_email",
            None,
        )

        founder = result[
            "founder_account"
        ]

        messages.success(
            request,
            (
                f"🎁 @{founder.handle} is now "
                "your FANZ Founder property."
            ),
        )

        return redirect(
            "founder_knowledge",
            handle=founder.handle,
        )

    from .founder_vending import (
        founder_coin_identity,
    )

    coin_identity = founder_coin_identity(
        claim.founder_account.handle
    )

    return render(
        request,
        "auctions/founder_gift_claim.html",
        {
            "claim": claim,
            "email_matches": email_matches,
            "suggested_sui_address": (
                claim.suggested_sui_address
            ),
            "coin_identity": coin_identity,
        },
    )


@login_required
@require_POST
def quote_founder_vending(request):
    wanted_handle = (
        request.POST.get("wanted_handle") or ""
    ).strip()

    budget_raw = (
        request.POST.get("budget_credits") or ""
    ).strip()

    payment_method = (
        request.POST.get("payment_method")
        or FounderCartItem.PAYMENT_CREDITS
    ).strip().lower()

    purchase_mode = (
        request.POST.get("purchase_mode")
        or FounderCartItem.MODE_SELF
    ).strip()

    sui_recipient_address = (
        request.POST.get("sui_recipient_address")
        or ""
    ).strip()

    gift_recipient_name = (
        request.POST.get("gift_recipient_name")
        or ""
    ).strip()

    gift_recipient_email = (
        request.POST.get("gift_recipient_email")
        or ""
    ).strip()

    gift_message = (
        request.POST.get("gift_message")
        or ""
    ).strip()

    checkout_origin = (
        request.POST.get("checkout_surface") or ""
    ).strip().lower() or None

    try:
        budget_credits = int(budget_raw)

        result = create_founder_vending_reservation(
            purchaser=request.user,
            wanted_handle=wanted_handle,
            budget_credits=budget_credits,
            payment_method=payment_method,
            purchase_mode=purchase_mode,
            checkout_origin=checkout_origin,
            sui_recipient_address=sui_recipient_address,
            gift_recipient_name=gift_recipient_name,
            gift_recipient_email=gift_recipient_email,
            gift_message=gift_message,
        )

    except (TypeError, ValueError):
        messages.error(
            request,
            "Budget must be a whole number of FANZ credits.",
        )

        return redirect(_founder_checkout_url(request, coin=bool(sui_recipient_address)))

    except FounderCartError as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(_founder_checkout_url(request, coin=bool(sui_recipient_address)))

    item = result["item"]

    messages.success(
        request,
        (
            f"@{item.wanted_handle} reserved. "
            f"List Price: "
            f"{item.list_price_credits:,} credits."
        ),
    )

    return redirect(_founder_checkout_url(request, item, vending_item=item.pk))


@login_required
@require_POST
def buy_founder_vending(request, item_id):
    item = get_object_or_404(
        FounderCartItem.objects.select_related(
            "cart",
        ),
        pk=item_id,
        cart__purchaser=request.user,
    )

    try:
        if (
            item.payment_method
            == FounderCartItem.PAYMENT_CREDITS
        ):
            result = purchase_founder_vending_reservation(
                purchaser=request.user,
                cart_item_id=item.pk,
            )

        elif item.payment_method in {
            FounderCartItem.PAYMENT_BTC,
            FounderCartItem.PAYMENT_DOGE,
        }:
            from .btcpay import (
                BTCPayError,
                create_payment_intent_invoice,
            )
            from .founder_cart_services import (
                create_external_founder_payment_intent,
            )

            intent, _ = (
                create_external_founder_payment_intent(
                    purchaser=request.user,
                    cart_item_id=item.pk,
                )
            )

            try:
                intent = create_payment_intent_invoice(
                    intent
                )
            except BTCPayError as exc:
                raise FounderCartError(
                    "Unable to create external "
                    "Founder checkout."
                ) from exc

            if not intent.btcpay_checkout_link:
                raise FounderCartError(
                    "BTCPay checkout link is unavailable."
                )

            return redirect(
                intent.btcpay_checkout_link
            )

        elif (
            item.payment_method
            == FounderCartItem.PAYMENT_SUI
        ):
            from .founder_cart_services import (
                create_external_founder_payment_intent,
            )
            from .sui_quote_services import (
                SuiPaymentQuoteError,
                founder_vending_reservation_is_active,
                freeze_founder_vending_sui_quote,
            )

            if item.payment_intent_id:
                # Never create a replacement obligation.
                intent = item.payment_intent
            else:
                if not founder_vending_reservation_is_active(item):
                    raise FounderCartError(
                        "Founder reservation is not awaiting payment."
                    )

                intent, _ = create_external_founder_payment_intent(
                    purchaser=request.user,
                    cart_item_id=item.pk,
                )

            try:
                intent, _ = freeze_founder_vending_sui_quote(
                    purchaser=request.user,
                    cart_item_id=item.pk,
                    payment_intent_id=intent.pk,
                )
            except SuiPaymentQuoteError as exc:
                raise FounderCartError(
                    "Unable to prepare SUI checkout."
                ) from exc

            return redirect(_founder_checkout_url(
                request, item, vending_item=item.pk,
                sui_payment_intent=intent.pk,
            ))

        else:
            raise FounderCartError(
                "Unsupported Founder payment method."
            )

        if result.get("expired"):
            messages.warning(
                request,
                (
                    f"Reservation for "
                    f"@{item.wanted_handle} expired. "
                    f"Your held credits were released."
                ),
            )

        elif result.get("already_purchased"):
            messages.info(
                request,
                (
                    f"@{item.wanted_handle} was "
                    f"already purchased."
                ),
            )

        elif result.get("purchased"):
            messages.success(
                request,
                (
                    f"🏡 You purchased "
                    f"@{item.wanted_handle} for "
                    f"{result['sale_price_credits']:,} "
                    f"credits."
                ),
            )

        else:
            messages.error(
                request,
                (
                    f"Purchase state for "
                    f"@{item.wanted_handle} "
                    f"could not be determined."
                ),
            )

    except FounderCartError as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect(_founder_checkout_url(request, item))


@login_required
@require_POST
def cancel_founder_vending(request, item_id):
    item = get_object_or_404(
        FounderCartItem.objects.select_related(
            "cart",
        ),
        pk=item_id,
        cart__purchaser=request.user,
    )

    try:
        cancel_founder_vending_reservation(
            purchaser=request.user,
            cart_item_id=item.pk,
        )

        messages.success(
            request,
            (
                f"Reservation for "
                f"@{item.wanted_handle} cancelled. "
                f"Your held credits were released."
            ),
        )

    except FounderCartError as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect(_founder_checkout_url(request, item))


@login_required
@require_POST
@csrf_protect
def founder_sui_payment_preflight(request):
    from .models import FounderCartItem, PaymentIntent
    from .sui_quote_services import founder_vending_sui_checkout_state

    def response(data, status=200):
        result = JsonResponse(data, status=status)
        result["Cache-Control"] = "no-store"
        return result

    try:
        intent = PaymentIntent.objects.get(
            pk=request.POST.get("payment_intent_id"),
            user=request.user,
            purpose="founder_purchase",
            settlement_source=PaymentIntent.SETTLEMENT_SUI,
        )
        item = FounderCartItem.objects.select_related("cart").get(
            pk=request.POST.get("vending_item"),
            payment_intent=intent,
            cart__purchaser=request.user,
        )
    except (
        PaymentIntent.DoesNotExist,
        FounderCartItem.DoesNotExist,
        TypeError, ValueError, OverflowError,
    ):
        return response({"can_pay": False}, status=409)

    state, details = founder_vending_sui_checkout_state(
        item=item, intent=intent,
    )
    if state != "pay":
        return response({"can_pay": False}, status=409)

    return response({
        "can_pay": True,
        "recipient_address": details["recipient_address"],
        "required_mist": str(details["required_mist"]),
    })


@login_required
@require_POST
def verify_founder_sui_payment(request):
    from .models import PaymentIntent
    from .sui_payment_services import (
        SuiPaymentSettlementError,
        settle_founder_sui_payment,
    )

    payment_intent_id = (
        request.POST.get(
            "payment_intent_id"
        )
    )

    tx_digest = (
        request.POST.get(
            "tx_digest",
            ""
        )
        .strip()
    )

    try:
        intent = (
            PaymentIntent.objects
            .select_related("user")
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="founder_purchase",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "SUI payment checkout was not found.",
        )

        return redirect(_founder_checkout_url(request))

    item = FounderCartItem.objects.filter(
        payment_intent=intent, cart__purchaser=request.user
    ).first()
    metadata = intent.metadata or {}

    recipient_address = str(
        metadata.get(
            "sui_recipient_address",
            "",
        )
    ).strip()

    try:
        minimum_amount_mist = int(
            metadata.get(
                "sui_required_mist",
                "0",
            )
        )
    except (
        TypeError,
        ValueError,
    ):
        minimum_amount_mist = 0

    if (
        not recipient_address
        or minimum_amount_mist <= 0
    ):
        messages.error(
            request,
            "SUI payment quote is missing "
            "or invalid.",
        )

        return redirect(_founder_checkout_url(
            request, item, sui_payment_intent=intent.pk
        ))

    try:
        intent, settled_now = (
            settle_founder_sui_payment(
                payment_intent_id=intent.pk,
                tx_digest=tx_digest,
                recipient_address=recipient_address,
                minimum_amount_mist=minimum_amount_mist,
            )
        )
    except SuiPaymentSettlementError as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(_founder_checkout_url(
            request, item, sui_payment_intent=intent.pk
        ))

    if item is not None and is_protected_founder_handle(item.wanted_handle):
        messages.warning(request, _protected_founder_notice(request))
    elif settled_now:
        messages.success(
            request,
            "SUI payment verified. "
            "Your Founder purchase is settling.",
        )
    else:
        messages.info(
            request,
            "This SUI payment was already verified.",
        )

    return redirect(_founder_checkout_url(request, item))


def _bakery_owned_asset_query(user):
    from django.conf import settings
    from django.db.models import Q
    from .models import CoinBakeryOrder

    query = Q(founder_account__owner_root=user)

    if getattr(settings, "COIN_BAKERY_REBRAND_ENABLED", False):
        query |= Q(pk__in=CoinBakeryOrder.objects.filter(
            buyer=user,
            status=CoinBakeryOrder.STATUS_PUBLISHED,
            asset__founder_account__isnull=True,
            asset__supply_fixed_at__isnull=False,
        ).values("asset_id"))

    return query


def _bakery_uploaded_rebrand_image(request, asset, icon_url):
    from .coin_bakery_services import CoinBakeryError, store_rebrand_artwork
    from .coin_rebrand_services import CoinRebrandPaymentError

    artwork = request.FILES.get("artwork")

    if artwork:
        try:
            return store_rebrand_artwork(asset, artwork)
        except CoinBakeryError as exc:
            raise CoinRebrandPaymentError(str(exc)) from exc

    if not icon_url:
        raise CoinRebrandPaymentError("Upload an image or enter an HTTPS URL.")

    return icon_url


def _bakery_asset_for_user(
    *,
    user,
    asset_id,
):
    asset = get_object_or_404(
        EconomyAsset.objects.select_related(
            "founder_account"
        ).filter(_bakery_owned_asset_query(user)),
        pk=asset_id,
        status=EconomyAsset.STATUS_ACTIVE,
        chain="sui",
    )

    publication_key = str(
        (asset.metadata or {}).get(
            "publication_key",
            ""
        )
    ).strip()

    if (
        not publication_key
        or not asset.coin_type
    ):
        raise Http404(
            "Founder coin is not available for rebranding."
        )

    return asset, publication_key


@login_required
@require_POST
def start_founder_coin_rebrand_checkout(request):
    from .coin_rebrand_services import (
        CoinRebrandPaymentError,
        create_coin_rebrand_vending_checkout,
    )

    asset_id = request.POST.get("asset_id")

    icon_url = str(
        request.POST.get(
            "icon_url",
            "",
        )
    ).strip()

    payment_method = str(
        request.POST.get(
            "payment_method",
            "",
        )
    ).strip().lower()

    if payment_method not in {
        "btc",
        "doge",
        "sui",
    }:
        messages.error(
            request,
            "Unsupported Coin Rebrand payment method.",
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    try:
        asset, publication_key = (
            _bakery_asset_for_user(
                user=request.user,
                asset_id=asset_id,
            )
        )
        icon_url = _bakery_uploaded_rebrand_image(
            request, asset, icon_url
        )

        from .sui_adapter import (
            SuiAdapterError,
            get_creator_coin_image_status,
        )

        status_response = (
            get_creator_coin_image_status(
                publication_key
            )
        )

        coin_image = status_response.get(
            "coin_image"
        )

        if not isinstance(
            coin_image,
            dict,
        ):
            raise SuiAdapterError(
                "Sui service returned no Coin Image status."
            )

        image_action = str(
            coin_image.get(
                "next_image_action",
                "",
            )
        ).strip().lower()

        if image_action == "genesis":
            raise CoinRebrandPaymentError(
                "Genesis branding is included with vending. "
                "Use the free Prepare Rebrand option instead."
            )

        if image_action != "rebrand":
            raise SuiAdapterError(
                "Sui service returned an invalid "
                "Coin Image action."
            )

        intent = create_coin_rebrand_vending_checkout(
            user=request.user,
            asset_id=asset.pk,
            publication_key=publication_key,
            icon_url=icon_url,
            payment_method=payment_method,
        )

    except (
        CoinRebrandPaymentError,
        SuiAdapterError,
        ValueError,
    ) as exc:
        messages.error(
            request,
            str(exc),
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    if payment_method in {
        "btc",
        "doge",
    }:
        if not intent.btcpay_checkout_link:
            messages.error(
                request,
                "BTCPay checkout link was not returned.",
            )
            return redirect(
                f"{reverse('sui_coin_bakery')}#coin-rebrands"
            )

        request.session[
            "founder_coin_rebrand_payment_intent_id"
        ] = intent.pk

        return redirect(
            intent.btcpay_checkout_link
        )

    return redirect(
        (
            f"{reverse('sui_coin_bakery')}"
            f"?rebrand_sui_payment_intent={intent.pk}"
            "#coin-rebrands"
        )
    )


@login_required
@require_POST
def verify_founder_coin_rebrand_sui_payment(
    request,
):
    from django.db import transaction
    from .coin_rebrand_services import (
        CoinRebrandPaymentError,
        record_coin_rebrand_sui_recovery_claim,
    )
    from .models import PaymentIntent
    from .payment_services import (
        PaymentFulfillmentError,
        fulfill_payment_intent,
    )
    from .sui_payment_services import (
        SuiPaymentSettlementError,
        settle_sui_payment,
    )

    payment_intent_id = _safe_rebrand_payment_id(
        request.POST.get("payment_intent_id", "")
    )

    tx_digest = str(
        request.POST.get(
            "tx_digest",
            "",
        )
    ).strip()

    try:
        intent = (
            PaymentIntent.objects
            .select_related(
                "vending_product",
            )
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="platform_service",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
                vending_product__product_key=(
                    "founder-coin-rebrand"
                ),
                vending_product__fulfillment_type=(
                    "coin_rebrand"
                ),
                metadata__payment_method="sui",
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        TypeError,
        ValueError,
    ):
        messages.error(
            request,
            "SUI Coin Rebrand checkout was not found.",
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    if request.POST.get("recovery_mode") == "manual":
        try:
            intent, created = record_coin_rebrand_sui_recovery_claim(
                user=request.user,
                payment_intent_id=intent.pk,
                tx_digest=tx_digest,
            )
        except CoinRebrandPaymentError as exc:
            messages.error(request, str(exc))
        else:
            if created:
                messages.success(
                    request,
                    "Recovery claim recorded for manual review. "
                    "Payment has not been verified.",
                )
            else:
                messages.info(
                    request,
                    "This recovery claim is already recorded. "
                    "Payment has not been verified.",
                )

        return redirect(
            f"{reverse('sui_coin_bakery')}"
            f"?rebrand_sui_payment_intent={intent.pk}"
            "#coin-rebrands"
        )

    from .models import CoinBakeryOrder

    metadata = intent.metadata or {}

    try:
        rebrand_asset_id = int(metadata.get("asset_id"))
    except (TypeError, ValueError):
        rebrand_asset_id = None

    if CoinBakeryOrder.objects.filter(
        asset_id=rebrand_asset_id
    ).exists():
        messages.error(
            request,
            "Standalone coin rebrands require BTC or DOGE."
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )


    recipient_address = str(
        metadata.get(
            "sui_recipient_address",
            "",
        )
    ).strip()

    try:
        minimum_amount_mist = int(
            metadata.get(
                "sui_required_mist",
                "0",
            )
        )
    except (
        TypeError,
        ValueError,
    ):
        minimum_amount_mist = 0

    if (
        not recipient_address
        or minimum_amount_mist <= 0
    ):
        messages.error(
            request,
            "SUI Coin Rebrand quote is missing "
            "or invalid.",
        )
        return redirect(
            (
                f"{reverse('sui_coin_bakery')}"
                f"?rebrand_sui_payment_intent="
                f"{intent.pk}"
                "#coin-rebrands"
            )
        )

    try:
        with transaction.atomic():
            locked = (
                PaymentIntent.objects
                .select_for_update()
                .get(pk=intent.pk, user=request.user)
            )

            # Pending/expired historical checkouts must not reopen
            # automatic settlement through the old wallet POST.
            if locked.status not in {
                "created", "invoice_created", "settled", "fulfilled"
            }:
                raise SuiPaymentSettlementError(
                    "Use historical payment recovery for this checkout."
                )

            intent, _ = settle_sui_payment(
                payment_intent_id=locked.pk,
                tx_digest=tx_digest,
                recipient_address=recipient_address,
                minimum_amount_mist=minimum_amount_mist,
            )

        intent, _ = fulfill_payment_intent(
            intent.pk
        )

    except (
        SuiPaymentSettlementError,
        PaymentFulfillmentError,
        PaymentIntent.DoesNotExist,
    ) as exc:
        messages.error(
            request,
            str(exc),
        )
        return redirect(
            (
                f"{reverse('sui_coin_bakery')}"
                f"?rebrand_sui_payment_intent="
                f"{intent.pk}"
                "#coin-rebrands"
            )
        )

    return redirect(
        "resume_founder_coin_rebrand",
        payment_intent_id=intent.pk,
    )


@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@csrf_protect
def resume_founder_coin_rebrand(
    request,
    payment_intent_id,
):
    from .coin_rebrand_services import (
        CoinRebrandPaymentError,
        PENDING_REBRAND_KEY,
        get_paid_coin_rebrand_entitlement,
        prepare_authorized_coin_rebrand,
        recoverable_coin_rebrand_payments,
        historical_coin_rebrand_sui_recovery_queryset,
    )

    # Historical bookmarks and prefetches only select an existing order.
    # They must never prepare an image or change a payment.
    if request.method in ("GET", "HEAD"):
        if recoverable_coin_rebrand_payments(
            user=request.user, payment_intent_id=payment_intent_id
        ) or historical_coin_rebrand_sui_recovery_queryset(
            request.user
        ).filter(pk=payment_intent_id).exists():
            return redirect(
                f"{reverse('sui_coin_bakery')}"
                f"?rebrand_payment_intent={payment_intent_id}#coin-rebrands"
            )
        return redirect(f"{reverse('sui_coin_bakery')}#coin-rebrands")

    # Legacy completion POSTs remain completion-only, including retries.
    action = request.POST.get("action", "complete")
    if action == "complete":
        from .payment_services import PaymentFulfillmentError, fulfill_payment_intent

        try:
            payments = recoverable_coin_rebrand_payments(
                user=request.user, payment_intent_id=payment_intent_id
            )
            if not payments:
                raise CoinRebrandPaymentError("Coin Rebrand payment was not found.")
            intent = payments[0]["intent"]
            if intent.status == "settled":
                intent, _ = fulfill_payment_intent(intent.pk)
            if intent.status != "fulfilled":
                raise CoinRebrandPaymentError("Coin Rebrand payment is not fulfilled.")
        except (CoinRebrandPaymentError, PaymentFulfillmentError) as exc:
            messages.error(request, str(exc))
            return redirect(f"{reverse('sui_coin_bakery')}#coin-rebrands")

        return redirect("resume_founder_coin_rebrand", payment_intent_id=intent.pk)

    if action != "prepare":
        return redirect(f"{reverse('sui_coin_bakery')}#coin-rebrands")

    from .sui_adapter import (
        SuiAdapterError,
        get_creator_coin_image_status,
    )

    try:
        (
            intent,
            asset,
            publication_key,
            icon_url,
        ) = get_paid_coin_rebrand_entitlement(
            user=request.user,
            payment_intent_id=payment_intent_id,
        )

        if PENDING_REBRAND_KEY in (asset.metadata or {}):
            prepared = prepare_authorized_coin_rebrand(
                user=request.user,
                asset_id=asset.pk,
                publication_key=publication_key,
                icon_url=icon_url,
                expected_image_action="rebrand",
                payment_intent_id=intent.pk,
            )
            price_usd = str(prepared.get("price_usd", ""))
        else:
            status_response = (
                get_creator_coin_image_status(
                    publication_key
                )
            )

            coin_image = status_response.get(
                "coin_image"
            )

            if not isinstance(
                coin_image,
                dict,
            ):
                raise SuiAdapterError(
                    "Sui service returned no Coin Image status."
                )

            image_action = str(
                coin_image.get(
                    "next_image_action",
                    "",
                )
            ).strip().lower()

            price_usd = str(
                coin_image.get(
                    "next_image_price_usd",
                    "",
                )
            ).strip()

            if image_action != "rebrand":
                raise SuiAdapterError(
                    "This paid entitlement cannot be "
                    "resumed because Sui no longer reports "
                    "a paid rebrand as the next image action."
                )

            prepared = prepare_authorized_coin_rebrand(
                user=request.user,
                asset_id=asset.pk,
                publication_key=publication_key,
                icon_url=icon_url,
                expected_image_action="rebrand",
                payment_intent_id=intent.pk,
            )

        prepared_action = str(
            prepared.get(
                "image_action",
                "",
            )
        ).strip().lower()

    except (
        CoinRebrandPaymentError,
        SuiAdapterError,
        ValueError,
    ) as exc:
        messages.error(
            request,
            str(exc),
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    request.session[
        "founder_coin_rebrand"
    ] = {
        "asset_id":
            asset.pk,
        "publication_key":
            publication_key,
        "handle":
            (asset.founder_account.handle if asset.founder_account else asset.symbol),
        "name":
            asset.name,
        "symbol":
            asset.symbol,
        "icon_url":
            prepared.get(
                "icon_url",
                icon_url,
            ),
        "owner_address":
            prepared.get(
                "owner_address",
                "",
            ),
        "transaction_bytes_b64":
            prepared.get(
                "transaction_bytes_b64",
                "",
            ),
        "prepared_at":
            prepared.get(
                "prepared_at",
                "",
            ),
        "image_action":
            prepared_action,
        "price_usd":
            prepared.get(
                "price_usd",
                price_usd,
            ),
        "payment_intent_id":
            intent.pk,
    }

    request.session.pop(
        "founder_coin_rebrand_payment_intent_id",
        None,
    )

    messages.success(
        request,
        "Coin Rebrand payment verified. "
        "Approve the Sui rebrand transaction with "
        "the current owner wallet.",
    )

    return redirect(
        f"{reverse('sui_coin_bakery')}#coin-rebrands"
    )


@login_required
@require_POST
def prepare_founder_coin_rebrand(request):
    asset_id = request.POST.get(
        "asset_id"
    )

    icon_url = str(
        request.POST.get(
            "icon_url",
            ""
        )
    ).strip()

    if not icon_url and not request.FILES.get("artwork"):
        messages.error(
            request,
            "Coin image URL is required.",
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    try:
        asset, publication_key = (
            _bakery_asset_for_user(
                user=request.user,
                asset_id=asset_id,
            )
        )
        icon_url = _bakery_uploaded_rebrand_image(
            request, asset, icon_url
        )

        from .coin_rebrand_services import (
            CoinRebrandPaymentError,
            PENDING_REBRAND_KEY,
            prepare_authorized_coin_rebrand,
            purchase_coin_rebrand_with_credits,
        )

        from .sui_adapter import (
            SuiAdapterError,
            get_creator_coin_image_status,
        )

        #
        # Sui is authoritative for whether the next
        # image operation is genesis or paid rebrand.
        #
        if PENDING_REBRAND_KEY in (asset.metadata or {}):
            pending = asset.metadata.get(PENDING_REBRAND_KEY)

            if (
                not isinstance(pending, dict)
                or pending.get("owner_root_id") != request.user.pk
                or pending.get("icon_url") != icon_url
            ):
                raise CoinRebrandPaymentError(
                    "An existing Coin Image transaction requires reconciliation."
                )

            image_action = pending.get("image_action")
            payment_intent_id = pending.get("payment_intent_id")

            prepared = prepare_authorized_coin_rebrand(
                user=request.user,
                asset_id=asset.pk,
                publication_key=publication_key,
                icon_url=icon_url,
                expected_image_action=image_action,
                payment_intent_id=payment_intent_id,
            )
            price_usd = str(prepared.get("price_usd", ""))

        else:
            status_response = (
                get_creator_coin_image_status(
                    publication_key
                )
            )

            coin_image = status_response.get(
                "coin_image"
            )

            if not isinstance(
                coin_image,
                dict,
            ):
                raise SuiAdapterError(
                    "Sui service returned no Coin Image status."
                )

            image_action = str(
                coin_image.get(
                    "next_image_action",
                    "",
                )
            ).strip().lower()

            price_usd = str(
                coin_image.get(
                    "next_image_price_usd",
                    "",
                )
            ).strip()

            if image_action not in {
                "genesis",
                "rebrand",
            }:
                raise SuiAdapterError(
                    "Sui service returned an invalid "
                    "Coin Image action."
                )

            payment_intent = None

            #
            # Genesis branding is included.
            #
            # Previously paid credit entitlements remain resumable.
            # New paid rebrands use external crypto checkout.
            #
            if image_action == "rebrand":
                (
                    payment_intent,
                    _,
                ) = (
                    purchase_coin_rebrand_with_credits(
                        user=request.user,
                        asset_id=asset.pk,
                        publication_key=publication_key,
                        icon_url=icon_url,
                        allow_new_purchase=False,
                    )
                )

            #
            # Never ask Sui to prepare a paid rebrand
            # until the entitlement above succeeded.
            #
            prepared = prepare_authorized_coin_rebrand(
                user=request.user,
                asset_id=asset.pk,
                publication_key=publication_key,
                icon_url=icon_url,
                expected_image_action=image_action,
                payment_intent_id=payment_intent.pk if payment_intent else None,
            )

            payment_intent_id = (
                payment_intent.pk if payment_intent else None
            )

        prepared_action = str(
            prepared.get(
                "image_action",
                "",
            )
        ).strip().lower()

    except (
        CoinRebrandPaymentError,
        SuiAdapterError,
        ValueError,
    ) as exc:
        messages.error(
            request,
            str(exc),
        )
        return redirect(
            f"{reverse('sui_coin_bakery')}#coin-rebrands"
        )

    request.session[
        "founder_coin_rebrand"
    ] = {
        "asset_id":
            asset.pk,
        "publication_key":
            publication_key,
        "handle":
            (asset.founder_account.handle if asset.founder_account else asset.symbol),
        "name":
            asset.name,
        "symbol":
            asset.symbol,
        "icon_url":
            prepared.get(
                "icon_url",
                icon_url,
            ),
        "owner_address":
            prepared.get(
                "owner_address",
                "",
            ),
        "transaction_bytes_b64":
            prepared.get(
                "transaction_bytes_b64",
                "",
            ),
        "prepared_at":
            prepared.get(
                "prepared_at",
                "",
            ),
        "image_action":
            prepared_action,
        "price_usd":
            prepared.get(
                "price_usd",
                price_usd,
            ),
        "payment_intent_id":
            payment_intent_id,
    }

    if image_action == "genesis":
        messages.success(
            request,
            "Genesis coin image prepared. "
            "This image is included with vending. "
            "Approve the Sui transaction with the "
            "current owner wallet.",
        )
    else:
        messages.success(
            request,
            "Existing paid Coin Rebrand entitlement "
            "reused. Approve the Sui transaction with "
            "the current owner wallet.",
        )

    return redirect(
        f"{reverse('sui_coin_bakery')}#coin-rebrands"
    )


@login_required
@require_POST
def verify_founder_coin_rebrand(request):
    asset_id = request.POST.get(
        "asset_id"
    )
    tx_digest = str(
        request.POST.get(
            "tx_digest",
            ""
        )
    ).strip()

    from .coin_rebrand_services import (
        CoinRebrandPaymentError,
        verify_authorized_coin_rebrand,
        reconcile_pending_coin_image,
    )
    from .sui_adapter import SuiAdapterError

    recovery_mode = request.POST.get("recovery_mode") == "reconcile_image"

    try:
        if recovery_mode:
            asset, receipt = reconcile_pending_coin_image(
                user=request.user,
                asset_id=asset_id,
                tx_digest=tx_digest,
            )
        else:
            asset, receipt = verify_authorized_coin_rebrand(
                user=request.user,
                asset_id=asset_id,
                payment_intent_id=request.POST.get("payment_intent_id"),
                tx_digest=tx_digest,
            )
    except (CoinRebrandPaymentError, SuiAdapterError, ValueError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('sui_coin_bakery')}#coin-rebrands")

    current = request.session.get("founder_coin_rebrand")
    if isinstance(current, dict) and (
        current.get("asset_id") == asset.pk
        and current.get("payment_intent_id") == receipt["payment_intent_id"]
    ):
        request.session.pop("founder_coin_rebrand", None)

    if recovery_mode:
        messages.success(
            request,
            "Existing Coin Image publication reconciled.",
        )
    else:
        messages.success(
            request,
            (
                f"{asset.symbol} coin rebrand verified "
                f"on Sui. Transaction: {tx_digest}"
            ),
        )

    return redirect(
        f"{reverse('sui_coin_bakery')}#coin-rebrands"
    )


def _founder_vending_context(request):
    from .models import PaymentIntent

    wallet = BidWallet.objects.filter(
        user=request.user
    ).first()

    vending_item = None

    vending_item_id = request.GET.get(
        "vending_item"
    )

    if vending_item_id:
        try:
            vending_item = (
                FounderCartItem.objects
                .select_related("cart")
                .filter(pk=vending_item_id, cart__purchaser=request.user)
                .first()
            )
        except (TypeError, ValueError):
            vending_item = None

    from .sui_quote_services import (
        founder_vending_reservation_is_active,
        founder_vending_sui_checkout_state,
    )

    sui_checkout = None
    sui_checkout_state = "blocked"

    sui_payment_intent_id = request.GET.get("sui_payment_intent")

    resolved_intent_id = sui_payment_intent_id

    # The item-only bookmark must also preserve the linked
    # historical obligation rather than offer a new purchase.
    if (
        sui_payment_intent_id is None
        and vending_item is not None
        and vending_item.payment_method == FounderCartItem.PAYMENT_SUI
        and vending_item.payment_intent_id
    ):
        resolved_intent_id = vending_item.payment_intent_id

    if resolved_intent_id:
        try:
            sui_intent = (
                PaymentIntent.objects
                .select_related("user")
                .get(
                    pk=resolved_intent_id,
                    user=request.user,
                    purpose="founder_purchase",
                    settlement_source=PaymentIntent.SETTLEMENT_SUI,
                )
            )

            payment_item = (
                FounderCartItem.objects
                .select_related("cart")
                .filter(
                    payment_intent=sui_intent,
                    cart__purchaser=request.user,
                )
                .first()
            )

            if payment_item is None or (
                vending_item_id
                and (
                    vending_item is None
                    or vending_item.pk != payment_item.pk
                )
            ):
                raise ValueError("SUI checkout does not match reservation.")

            vending_item = payment_item

            sui_checkout_state, payment_details = (
                founder_vending_sui_checkout_state(
                    item=payment_item,
                    intent=sui_intent,
                )
            )

            if sui_checkout_state in {"pay", "recover"}:
                sui_checkout = {
                    "payment_intent_id": sui_intent.pk,
                    "can_pay": sui_checkout_state == "pay",
                }

                # Never place payment instructions into the
                # context of a verification-only historical page.
                if sui_checkout_state == "pay":
                    sui_checkout.update(payment_details)

        except (
            PaymentIntent.DoesNotExist,
            TypeError,
            ValueError,
        ):
            sui_checkout = None
            sui_checkout_state = "blocked"

    vending_coin_identity = None

    if vending_item is not None:
        from .founder_vending import (
            founder_coin_identity,
        )

        vending_coin_identity = (
            founder_coin_identity(
                vending_item.wanted_handle
            )
        )

    protected = bool(
        vending_item and is_protected_founder_handle(vending_item.wanted_handle)
    )

    vending_buy_allowed = bool(vending_item and not protected)

    if (
        vending_item is not None
        and vending_item.payment_method == FounderCartItem.PAYMENT_SUI
    ):
        vending_buy_allowed = bool(
            not protected
            and founder_vending_reservation_is_active(vending_item)
            and (
                (
                    vending_item.payment_intent_id is None
                    and sui_payment_intent_id is None
                )
                or sui_checkout_state == "prepare"
            )
        )

    return {
        "vending_buy_allowed": vending_buy_allowed,
        "protected_founder_checkout": protected,
        "protected_founder_notice": _protected_founder_notice(request),
        "protected_hold_cancel_allowed": bool(
            protected and vending_item.payment_method == FounderCartItem.PAYMENT_CREDITS
            and vending_item.payment_intent_id is None
        ),
        "wallet": wallet,
        "vending_item": vending_item,
        "sui_checkout": sui_checkout,
        "vending_coin_identity": vending_coin_identity,
    }


def _safe_rebrand_payment_id(value):
    value = str(value or "")
    if not (
        1 <= len(value) <= 19
        and value.isascii()
        and value.isdecimal()
    ):
        return None
    number = int(value)
    if not 0 < number <= 9223372036854775807:
        return None
    return number


def _founder_rebrand_context(request):
    from django.utils.dateparse import parse_datetime
    from .coin_rebrand_services import (
        recoverable_coin_rebrand_payments,
        historical_coin_rebrand_sui_recovery_queryset,
        SUI_RECOVERY_CLAIM_STATUSES,
        PENDING_REBRAND_KEY,
    )

    recoveries = recoverable_coin_rebrand_payments(user=request.user)
    rebrand_sui_checkout = None
    historical_sui_recoveries = list(
        historical_coin_rebrand_sui_recovery_queryset(request.user)
        .exclude(pk__in=[row["intent"].pk for row in recoveries])
        .order_by("-pk")
    )
    selected_sui = None
    selected_id = (
        request.GET.get("rebrand_sui_payment_intent")
        or request.GET.get("rebrand_payment_intent")
    )

    selected_id = _safe_rebrand_payment_id(selected_id)

    for recovery in recoveries:
        intent = recovery["intent"]
        recovery["selected"] = intent.pk == selected_id

        if (
            recovery["selected"]
            and recovery["method"] == "sui"
            and intent.status in SUI_RECOVERY_CLAIM_STATUSES
        ):
            selected_sui = intent

    # Only the ordinary current-owner recovery path may expose a quote.
    ordinary_sui_checkout = selected_sui is not None
    if selected_sui is None:
        selected_sui = next(
            (
                intent for intent in historical_sui_recoveries
                if intent.pk == selected_id
            ),
            None,
        )

    if selected_sui is not None:
        intent = selected_sui
        metadata = intent.metadata or {}
        quote_metadata = metadata if ordinary_sui_checkout else {}
        try:
            expires = parse_datetime(quote_metadata.get("sui_quote_expires_at", ""))
        except (TypeError, ValueError):
            expires = None
        try:
            valid_amount = int(quote_metadata.get("sui_required_mist", 0)) > 0
        except (ValueError, TypeError, OverflowError):
            valid_amount = False

        rebrand_sui_checkout = {
            "payment_intent_id": intent.pk,
            "can_recover": (
                metadata.get("service") == "founder_coin_rebrand"
                and str(metadata.get("owner_root_id"))
                == str(request.user.pk)
            ),
            "recovery_claims": (
                metadata.get("sui_recovery_claims", [])
                if isinstance(metadata.get("sui_recovery_claims", []), list)
                else []
            ),
            "amount_sui": quote_metadata.get("sui_amount", ""),
            "required_mist": quote_metadata.get("sui_required_mist", ""),
            "recipient_address": quote_metadata.get("sui_recipient_address", ""),
            "sui_usd_price": quote_metadata.get("sui_usd_price", ""),
            "quote_expires_at": quote_metadata.get("sui_quote_expires_at", ""),
            "can_pay": bool(
                ordinary_sui_checkout
                and intent.status in ("created", "invoice_created")
                and expires and timezone.is_aware(expires)
                and expires > timezone.now() and valid_amount
                and quote_metadata.get("sui_recipient_address")
            ),
        }

    # Put the requested historical invoice first without hiding other orders.
    recoveries.sort(key=lambda row: not row["selected"])

    bakery_assets = (
        EconomyAsset.objects
        .filter(
            _bakery_owned_asset_query(request.user),
            status=EconomyAsset.STATUS_ACTIVE,
            chain="sui",
            coin_type__isnull=False,
        )
        .select_related("founder_account")
        .order_by(
            "founder_account__handle_length",
            "founder_account__handle",
        )
    )

    bakery_assets = [
        asset
        for asset in bakery_assets
        if (asset.metadata or {}).get(
            "publication_key"
        )
    ]

    image_recoveries = []

    for asset in bakery_assets:
        pending = (asset.metadata or {}).get(PENDING_REBRAND_KEY)

        if not isinstance(pending, dict):
            continue

        own_preparation = pending.get("owner_root_id") == request.user.pk

        image_recoveries.append({
            "asset_id": asset.pk,
            "handle": (asset.founder_account.handle if asset.founder_account else asset.symbol),
            "own_preparation": own_preparation,
            "tx_digest": (
                pending.get("tx_digest", "") if own_preparation else ""
            ),
        })

    bakery_rebrand = request.session.get("founder_coin_rebrand")

    # Never expose an earlier owner's stale signing session.
    if isinstance(bakery_rebrand, dict):
        session_asset = next(
            (
                asset for asset in bakery_assets
                if asset.pk == bakery_rebrand.get("asset_id")
            ),
            None,
        )
        pending = (
            (session_asset.metadata or {}).get(PENDING_REBRAND_KEY)
            if session_asset is not None else None
        )
        prepared = pending.get("prepared") if isinstance(pending, dict) else None

        if not (
            isinstance(pending, dict)
            and pending.get("owner_root_id") == request.user.pk
            and isinstance(prepared, dict)
            and pending.get("payment_intent_id")
                == bakery_rebrand.get("payment_intent_id")
            and all(
                bakery_rebrand.get(key) == prepared.get(key)
                for key in (
                    "publication_key", "icon_url", "owner_address",
                    "image_action", "transaction_bytes_b64",
                )
            )
        ):
            bakery_rebrand = None
    else:
        bakery_rebrand = None

    return {
        "rebrand_sui_checkout": rebrand_sui_checkout,
        "rebrand_recoveries": recoveries,
        "historical_sui_recoveries": historical_sui_recoveries,
        "bakery_assets": bakery_assets,
        "bakery_rebrand": bakery_rebrand,
        "image_recoveries": image_recoveries,
    }


def _founder_item_checkout_origin(item):
    if item is None:
        return None

    if item.checkout_origin in (
        FounderCartItem.CHECKOUT_TIENDA,
        FounderCartItem.CHECKOUT_SUI,
    ):
        return item.checkout_origin

    # Historical records have no stored origin. Retain the old address
    # fallback, but do not guess the origin of address-free records.
    if item.sui_recipient_address:
        return FounderCartItem.CHECKOUT_SUI

    return None


def _founder_checkout_url(request, item=None, *, coin=False, **params):
    from urllib.parse import urlencode

    origin = _founder_item_checkout_origin(item)
    if origin is not None:
        coin = origin == FounderCartItem.CHECKOUT_SUI
    else:
        coin = coin or (
            (request.POST.get("checkout_surface") or "").strip().lower()
            == FounderCartItem.CHECKOUT_SUI
        )
    url = reverse("sui_coin_bakery" if coin else "founder_tienda")
    if params:
        url += "?" + urlencode(params)
    return url


def _sui_coin_bakery_context(request, *, profile_url=None):
    from django.conf import settings
    from .models import CoinBakeryOrder

    context = {
        "coin_checkout": True,
        "bakery_v2": getattr(settings, "COIN_BAKERY_V2_ENABLED", False),
        "bakery_creation_enabled": getattr(
            settings, "COIN_BAKERY_CREATION_ENABLED", False
        ),
        "bakery_legacy_checkout": (
            "vending_item" in request.GET
            or "sui_payment_intent" in request.GET
        ),
    }

    if context["bakery_v2"] and request.user.is_authenticated:
        context["bakery_orders"] = (
            CoinBakeryOrder.objects
            .filter(buyer=request.user)
            .select_related("asset", "payment_intent")
            .order_by("-created_at")[:50]
        )
    if request.user.is_authenticated:
        checkout = _founder_vending_context(request)
        item = checkout["vending_item"]
        if _founder_item_checkout_origin(item) == FounderCartItem.CHECKOUT_TIENDA:
            params = {"vending_item": item.pk}
            if "sui_payment_intent" in request.GET:
                params["sui_payment_intent"] = request.GET["sui_payment_intent"]
            elif checkout["sui_checkout"]:
                params["sui_payment_intent"] = checkout["sui_checkout"]["payment_intent_id"]
            return None, redirect(_founder_checkout_url(request, item, **params))
        context.update(checkout)
        context.update(_founder_rebrand_context(request))
    else:
        from urllib.parse import urlencode

        checkout_url = profile_url or reverse("sui_coin_bakery")
        for key in (
            "rebrand_sui_payment_intent", "rebrand_payment_intent"
        ):
            selected_id = _safe_rebrand_payment_id(request.GET.get(key))
            if selected_id is not None:
                checkout_url += (
                    "?" + urlencode({key: selected_id}) + "#coin-rebrands"
                )
                break

        context["bakery_login_next"] = checkout_url

    return context, None


def sui_coin_bakery(request):
    from django.http import HttpResponseNotAllowed

    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    context, redirect_response = _sui_coin_bakery_context(request)
    if redirect_response is not None:
        return redirect_response
    return render(request, "auctions/sui_coin_bakery.html", context)


def founder_tienda(request):
    # Honor legacy rebrand bookmarks; no payment action happens on return.
    from urllib.parse import urlencode
    from .coin_rebrand_services import (
        recoverable_coin_rebrand_payments,
        historical_coin_rebrand_sui_recovery_queryset,
    )

    if request.method in ("GET", "HEAD"):
        for key in ("rebrand_sui_payment_intent", "rebrand_payment_intent"):
            if request.GET.get(key):
                return redirect(
                    reverse("sui_coin_bakery")
                    + "?" + urlencode({key: request.GET[key]})
                    + "#coin-rebrands"
                )

    is_guest = not request.user.is_authenticated
    rebrand_recovery_available = False
    if not is_guest:
        recoveries = recoverable_coin_rebrand_payments(user=request.user)
        rebrand_recovery_available = bool(recoveries) or (
            historical_coin_rebrand_sui_recovery_queryset(request.user).exists()
        )

        # Old BTCPay sessions may return to the former Tienda storefront.
        # Consume only the navigation marker, never the payment record.
        pending_id = request.session.get("founder_coin_rebrand_payment_intent_id")
        if request.method == "GET" and not request.GET and pending_id is not None:
            if any(str(row["intent"].pk) == str(pending_id) for row in recoveries):
                request.session.pop("founder_coin_rebrand_payment_intent_id", None)
                return redirect(
                    reverse("sui_coin_bakery")
                    + "?" + urlencode({"rebrand_payment_intent": pending_id})
                    + "#coin-rebrands"
                )
    if is_guest and request.method not in ("GET", "HEAD"):
        from django.http import HttpResponseNotAllowed

        return HttpResponseNotAllowed(["GET", "HEAD"])

    fixed_inventory = (
        FounderListing.objects
        .filter(
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_FIXED,
            status=FounderListing.STATUS_ACTIVE,
        )
        .select_related(
            "founder_account",
            "seller_root",
        )
    )

    # Premium is a curated storefront, not the complete Fixed
    # inventory. Keep five regular Founder properties and five
    # premium-short properties visible while every active Fixed
    # listing remains searchable and directly purchasable.
    fixed_regular = list(
        fixed_inventory
        .filter(founder_account__handle_length__gte=3)
        .order_by(
            "fixed_price_credits",
            "founder_account__handle",
        )[:5]
    )

    fixed_short = list(
        fixed_inventory
        .filter(founder_account__handle_length__lte=2)
        .order_by(
            "fixed_price_credits",
            "founder_account__handle",
        )[:5]
    )

    fixed_listings = sorted(
        fixed_regular + fixed_short,
        key=lambda listing: (
            listing.fixed_price_credits,
            listing.founder_account.handle_length,
            listing.founder_account.handle,
        ),
    )

    blind_listings = (
        FounderListing.objects
        .filter(
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            status=FounderListing.STATUS_ACTIVE,
        )
        .select_related(
            "founder_account",
            "seller_root",
        )
        .order_by(
            "ends_at",
            "founder_account__handle",
        )
    )

    if not is_guest:
        blind_listings = blind_listings.annotate(
            bidder_count=Count(
                "bids__bidder_root",
                distinct=True,
            ),
            viewer_is_high_bidder=Exists(
                FounderBid.objects.filter(
                    listing=OuterRef("pk"),
                    bidder_root=request.user,
                    status=FounderBid.STATUS_ACTIVE,
                )
            ),
        )

    wasteland_listings = (
        FounderListing.objects
        .filter(
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_SWAMP,
            status=FounderListing.STATUS_ACTIVE,
        )
        .select_related(
            "founder_account",
            "seller_root",
        )
        .order_by(
            "founder_account__handle",
        )
    )
    p2p_queryset = (
        FounderListing.objects
        .filter(
            listing_source=FounderListing.SOURCE_P2P,
            status=FounderListing.STATUS_ACTIVE,
        )
        .select_related(
            "founder_account",
            "founder_account__current_account",
            "seller_root",
        )
        .order_by(
            "-created_at",
            "founder_account__handle",
        )
    )

    p2p_paginator = Paginator(
        p2p_queryset,
        10,
    )

    p2p_page = p2p_paginator.get_page(
        request.GET.get("p2p_page")
    )

    # Guests receive only public inventory. Do not enter the member-only
    # wallet, cart, payment, coin-rebrand or personal bid code below.
    if is_guest:
        return render(
            request,
            "auctions/founder_tienda_guest.html",
            {
                "fixed_listings": fixed_listings,
                "blind_listings": blind_listings,
                "wasteland_listings": wasteland_listings,
                "p2p_page": p2p_page,
            },
        )

    p2p_founder_ids = [
        listing.founder_account_id
        for listing in p2p_page.object_list
    ]

    p2p_creator_coins = {
        asset.founder_account_id: asset
        for asset in (
            EconomyAsset.objects
            .filter(
                founder_account_id__in=p2p_founder_ids
            )
        )
    }

    for listing in p2p_page.object_list:
        listing.creator_coin_display = (
            p2p_creator_coins.get(
                listing.founder_account_id
            )
        )


    checkout = _founder_vending_context(request)
    item = checkout["vending_item"]
    if _founder_item_checkout_origin(item) == FounderCartItem.CHECKOUT_SUI:
        params = {"vending_item": item.pk}
        if "sui_payment_intent" in request.GET:
            params["sui_payment_intent"] = request.GET["sui_payment_intent"]
        elif checkout["sui_checkout"]:
            params["sui_payment_intent"] = checkout["sui_checkout"]["payment_intent_id"]
        return redirect(_founder_checkout_url(request, item, **params))

    return render(
        request,
        "auctions/founder_tienda.html",
        {
            "fixed_listings": fixed_listings,
            "blind_listings": blind_listings,
            "wasteland_listings": wasteland_listings,
            "p2p_page": p2p_page,
            "rebrand_recovery_available": rebrand_recovery_available,
            **checkout,
        },
    )


@login_required
@require_POST
def buy_founder_p2p_listing(
    request,
    listing_id,
):
    from .payment_policy import (
        CONTEXT_FOUNDER_P2P,
        payment_method_allowed,
        seller_is_platform,
    )

    listing = get_object_or_404(
        FounderListing.objects.select_related(
            "founder_account",
            "seller_root",
        ),
        pk=listing_id,
        listing_source=FounderListing.SOURCE_P2P,
        status=FounderListing.STATUS_ACTIVE,
        sale_type=FounderListing.SALE_FIXED,
    )

    if request.POST.get("confirm") != "yes":
        messages.error(
            request,
            _("Founder purchase confirmation is required."),
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )

    payment_method = str(
        request.POST.get(
            "payment_method",
            "credits",
        )
    ).strip().lower()

    authorized_seller = seller_is_platform(
        listing.seller_root
    )

    if not payment_method_allowed(
        context=CONTEXT_FOUNDER_P2P,
        payment_method=payment_method,
        seller_is_platform=authorized_seller,
    ):
        messages.error(
            request,
            _(
                "That payment method is not available "
                "for this Owner Listing."
            ),
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )

    # Ordinary-user P2P remains Credits-only.
    if payment_method == "credits":
        try:
            result = purchase_p2p_fixed_listing(
                listing=listing,
                buyer=request.user,
            )

            messages.success(
                request,
                _(
                    "🏡 You now own @%(handle)s "
                    "for %(credits)s credits."
                ) % {
                    "handle":
                        result["founder_account"].handle,
                    "credits":
                        result["sale_price_credits"],
                },
            )

        except Exception as exc:
            messages.error(
                request,
                str(exc),
            )

        return redirect(
            "founder_tienda"
        )

    # External rails are available only for an
    # authorized FANZ-operated seller.
    if not authorized_seller:
        messages.error(
            request,
            _(
                "External payment rails are not "
                "available for this Owner Listing."
            ),
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )

    try:
        from .p2p_payment_services import (
            P2PPaymentError,
            create_p2p_external_payment_intent,
            freeze_p2p_sui_quote,
        )

        intent, _created = (
            create_p2p_external_payment_intent(
                listing=listing,
                buyer=request.user,
                payment_method=payment_method,
                sui_recipient_address=(
                    request.POST.get(
                        "sui_recipient_address",
                        "",
                    )
                ),
            )
        )

        if payment_method in {
            "btc",
            "doge",
        }:
            from .btcpay import (
                BTCPayError,
                create_payment_intent_invoice,
            )

            try:
                intent = (
                    create_payment_intent_invoice(
                        intent
                    )
                )
            except BTCPayError as exc:
                raise P2PPaymentError(
                    f"{payment_method.upper()} payments "
                    "are temporarily unavailable. "
                    "Please try again later."
                ) from exc

            if not intent.btcpay_checkout_link:
                raise P2PPaymentError(
                    f"{payment_method.upper()} checkout "
                    "is temporarily unavailable. "
                    "Please try again later."
                )

            return redirect(
                intent.btcpay_checkout_link
            )

        if payment_method == "sui":
            intent, _quote_metadata = freeze_p2p_sui_quote(
                payment_intent_id=intent.pk,
            )

            return redirect(
                f"{reverse('confirm_founder_p2p_purchase', kwargs={'listing_id': listing.pk})}"
                f"?sui_payment_intent={intent.pk}"
            )

        raise RuntimeError(
            "Unsupported external "
            "Owner Listing payment method."
        )

    except Exception as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(
            "confirm_founder_p2p_purchase",
            listing_id=listing.pk,
        )


@login_required
def buy_founder_tienda_listing(request, listing_id):
    if request.method != "POST":
        return redirect(
            "confirm_founder_tienda_purchase",
            listing_id=listing_id,
        )

    if request.POST.get("confirm") != "yes":
        messages.error(
            request,
            _("Founder purchase confirmation is required."),
        )
        return redirect(
            "confirm_founder_tienda_purchase",
            listing_id=listing_id,
        )

    listing = get_object_or_404(
        FounderListing,
        pk=listing_id,
    )

    try:
        result = purchase_tienda_fixed_listing(
            listing=listing,
            buyer=request.user,
        )

        messages.success(
            request,
            _(
                "🏡 You now own @%(handle)s for %(credits)s credits."
            ) % {
                "handle": result["founder_account"].handle,
                "credits": result["sale_price_credits"],
            },
)

    except Exception as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect("founder_tienda")

@login_required
def bid_founder_tienda_listing(request, listing_id):
    if request.method != "POST":
        return redirect("founder_tienda")

    listing = get_object_or_404(
        FounderListing,
        pk=listing_id,
    )

    try:
        amount = int(
            request.POST.get("amount_credits", 0)
        )
    except (TypeError, ValueError):
        messages.error(
            request,
            _("Invalid Founder bid amount."),
        )
        return redirect("founder_tienda")

    try:
        result = place_founder_blind_bid(
            listing=listing,
            bidder=request.user,
            amount_credits=amount,
        )

        messages.success(
            request,
            _(
                "💰 Funded offer of %(credits)s credits placed on @%(handle)s."
            ) % {
                "credits": result["bid"].amount_credits,
                "handle": listing.founder_account.handle,
            },
        )

    except Exception as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect("founder_tienda")


@login_required
def pay_user_short(request, pay_code):
    target_wallet = get_object_or_404(BidWallet, pay_code=pay_code)
    return pay_user(request, target_wallet.wallet_code)


@login_required
def node_dashboard(request):
    try:
        node = NodeProfile.objects.get(user=request.user)
    except NodeProfile.DoesNotExist:
        return render(request, "auctions/node_dashboard.html", {"error": "You are not a node."})


    node_wallet, _ = BidWallet.objects.get_or_create(user=request.user)

    # Commission transactions only
    commissions = WalletTransaction.objects.filter(
        receiver=node_wallet,
        transaction_type="commission"
    ).order_by("-created_at")

    total_earned = commissions.aggregate(
        total=Sum("amount")
    )["total"] or 0

    return render(request, "auctions/node_dashboard.html", {
        "node": node,
        "wallet": node_wallet,
        "commissions": commissions[:20],
        "total_earned": total_earned
    })

@login_required
def ai_home(request):
    conversations = (
        AIConversation.objects
        .filter(user=request.user)
        .order_by("-is_pinned", "-updated_at")
    )

    return render(request, "auctions/ai_home.html", {
        "conversations": conversations,
    })


@login_required
def toggle_favorite_auction(request, auction_id):
    auction = get_object_or_404(Auction, id=auction_id)

    favorite, created = FavoriteAuction.objects.get_or_create(
        user=request.user,
        auction=auction,
    )

    if not created:
        favorite.delete()

    return redirect(request.META.get("HTTP_REFERER", "auction_list"))


@login_required
def buy_now_auction(request, auction_id):
    auction = get_object_or_404(Auction, id=auction_id)

    if request.method != "POST":
        return redirect("auction_detail", auction_id=auction.id)

    wallet, created = BidWallet.objects.get_or_create(user=request.user)

    current_price = auction.current_price
    buy_now_price = current_price + Decimal("25.00")

    if wallet.credits < buy_now_price:
        messages.error(request, "Not enough credits to buy this item now.")
        return redirect("auction_detail", auction_id=auction.id)

    wallet.credits -= buy_now_price
    wallet.save(update_fields=["credits"])

    WalletTransaction.objects.create(
        sender=wallet,
        receiver=None,
        amount=buy_now_price,
        transaction_type="purchase",
        reference=f"Buy Now purchase: {auction.title}"
)

    messages.success(
        request,
        f"You bought {auction.title} now for {buy_now_price} credits."
    )
    
    try:
        send_buy_now_email(auction, request.user, buy_now_price)
        send_digital_delivery_message(
            user=request.user,
            auction=auction,
            event_type="buy_now",
        )
        ai_log("BUY_NOW_DELIVERY_SENT", auction_id=auction.id, title=auction.title, user_email=request.user.email)

    
    except Exception as e:
        ai_log("BUY_NOW_DELIVERY_FAILED", auction_id=auction.id, title=auction.title, error=str(e))


    return redirect("auction_detail", auction_id=auction.id)

def send_buy_now_email(auction, user, buy_now_price):
    from .email_preferences import essential_email_unsubscribe_url

    subject = f"Download for: {auction.title}"

    context = {
        "auction": auction,
        "user": user,
        "buy_now_price": buy_now_price,
        "digital_item": auction.digital_item,
        "delivery_url": auction.digital_item.delivery_url,
        "unsubscribe_url": essential_email_unsubscribe_url(user),
    }

    text_body = render_to_string("emails/buy_now_purchase.txt", context)
    html_body = render_to_string("emails/buy_now_purchase.html", context)

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=None,
        to=[user.email],
    )

    email.attach_alternative(html_body, "text/html")
    email.send()


from .platform_media_forms import PlatformMediaUploadForm
from .platform_media_services import save_platform_media
from .models import PlatformMediaAsset


@login_required
@require_POST
def platform_media_toggle(request, user_id, asset_id):
    """Activate or deactivate an account media asset."""
    if request.user.username.lower() != "dj":
        raise Http404("Not found")

    target_user = get_object_or_404(
        User,
        pk=user_id,
        is_active=True,
        profile__is_platform_account=True,
    )

    with transaction.atomic():
        asset = get_object_or_404(
            PlatformMediaAsset.objects.select_for_update(),
            pk=asset_id,
            account=target_user,
        )

        asset.is_active = not asset.is_active
        asset.save(update_fields=["is_active"])

    messages.success(
        request,
        (
            f"Image #{asset.pk} "
            f"{'activated' if asset.is_active else 'deactivated'}."
        ),
    )

    return redirect(
        "platform_account_media",
        user_id=target_user.pk,
    )


@login_required
def platform_account_media(request, user_id):
    """DJ-only reusable media library for platform accounts."""
    if request.user.username.lower() != "dj":
        raise Http404("Not found")

    target_user = get_object_or_404(
        User.objects.select_related("profile"),
        pk=user_id,
        is_active=True,
        profile__is_platform_account=True,
    )

    if request.method == "POST":
        form = PlatformMediaUploadForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():
            created, duplicates = save_platform_media(
                target_user,
                form.cleaned_data["images"],
            )

            messages.success(
                request,
                (
                    f"{created} images uploaded. "
                    f"{duplicates} duplicates skipped."
                ),
            )

            return redirect(
                "platform_account_media",
                user_id=target_user.pk,
            )
    else:
        form = PlatformMediaUploadForm()

    assets = PlatformMediaAsset.objects.filter(
        account=target_user,
    )

    return render(
        request,
        "auctions/platform_account_media.html",
        {
            "target_account": target_user,
            "form": form,
            "assets": assets,
            "total_images": assets.count(),
            "active_images": assets.filter(
                is_active=True
            ).count(),
        },
    )

@login_required
def platform_accounts_dashboard(request):
    if request.user.username.lower() != "dj":
        raise Http404("Not found")

    platform_profiles = list(
        UserProfile.objects
        .select_related("user")
        .filter(is_platform_account=True)
        .order_by("user__username")
    )

    platform_by_username = {
        profile.user.username.lower(): profile
        for profile in platform_profiles
    }

    platform_founders = list(
        FounderAccount.objects
        .filter(
            owner_root=request.user,
        )
        .order_by("handle")
    )

    economy_assets = {
        asset.founder_account_id: asset
        for asset in (
            EconomyAsset.objects
            .filter(
                founder_account__in=platform_founders
            )
        )
    }

    active_p2p_listings = {
        listing.founder_account_id: listing
        for listing in (
            FounderListing.objects
            .filter(
                founder_account__in=platform_founders,
                listing_source=FounderListing.SOURCE_P2P,
                status=FounderListing.STATUS_ACTIVE,
            )
        )
    }

    short_account_rows = []

    for founder in platform_founders:
        handle = founder.handle

        if len(handle) > 4:
            continue

        asset = economy_assets.get(
            founder.id
        )

        active_listing = (
            active_p2p_listings.get(
                founder.id
            )
        )

        profile = platform_by_username.get(
            handle.lower()
        )

        coin_quantity = None
        coin_max_supply = None

        if asset:
            divisor = 10 ** asset.decimals

            coin_quantity = (
                asset.genesis_supply_base_units
                / divisor
            )

            if asset.supply_fixed_at:
                coin_max_supply = coin_quantity

        short_account_rows.append({
            "founder": founder,
            "profile": profile,
            "asset": asset,
            "active_listing": active_listing,
            "has_active_listing":
                bool(active_listing),
            "has_coin": bool(asset),
            "coin_quantity": coin_quantity,
            "coin_max_supply": coin_max_supply,
            "coin_active": bool(
                asset
                and asset.status
                == EconomyAsset.STATUS_ACTIVE
            ),
            "supply_fixed": bool(
                asset
                and asset.supply_fixed_at
            ),
        })

    founder_handles = {
        founder.handle.lower()
        for founder in platform_founders
    }

    other_platform_accounts = [
        profile
        for profile in platform_profiles
        if profile.user.username.lower()
        not in founder_handles
    ]

    profile = getattr(
        request.user,
        "profile",
        None,
    )

    platform_sui_address = (
        profile.sui_address
        if profile
        else ""
    )

    return render(
        request,
        "auctions/platform_accounts.html",
        {
            "short_account_rows":
                short_account_rows,
            "other_platform_accounts":
                other_platform_accounts,
            "platform_sui_address":
                platform_sui_address,
        },
    )


@login_required
def create_platform_account(request):
    if request.user.username.lower() != "dj":
        raise Http404("Not found")

    if request.method == "POST":
        form = PlatformAccountForm(request.POST)

        if form.is_valid():
            username = form.cleaned_data["username"]
            display_name = form.cleaned_data["display_name"]

            user = User(
                username=username,
                email=f"{username.lower()}@platform.invalid",
                is_active=True,
                is_staff=False,
                is_superuser=False,
            )

            user.set_unusable_password()
            user.save()

            profile, _ = UserProfile.objects.get_or_create(
                user=user
            )

            profile.display_name = display_name
            profile.is_platform_account = True
            profile.is_official = True

            profile.save(
                update_fields=[
                    "display_name",
                    "is_platform_account",
                    "is_official",
                ]
            )

            from .wallet_provisioning import provision_wallet

            provision_wallet(user)

            messages.success(
                request,
                f"Platform account @{username} created."
            )

            return redirect(
                "platform_accounts_dashboard"
            )

    else:
        form = PlatformAccountForm()

    return render(
        request,
        "auctions/create_platform_account.html",
        {
            "form": form,
        },
    )

@login_required
@require_POST
def login_as_platform_account(request, user_id):
    if request.user.username.lower() != "dj":
        raise Http404("Not found")

    target_user = get_object_or_404(
        User.objects.select_related("profile"),
        id=user_id,
        is_active=True,
        profile__is_platform_account=True,
    )

    if target_user == request.user:
        return redirect("platform_accounts_dashboard")

    original_user_id = request.user.id

    backend = settings.AUTHENTICATION_BACKENDS[0]

    login(
        request,
        target_user,
        backend=backend,
    )

    request.session["platform_original_user_id"] = original_user_id

    messages.success(
        request,
        f"You are now using @{target_user.username}."
    )

    next_url = request.POST.get("next")

    if next_url == "edit_profile":
        return redirect("edit_profile")

    if next_url == "create_post":
        return redirect("feed_home")

    return redirect(
        "public_profile_root",
        username=target_user.username,
    )

@login_required
@require_POST
def return_from_platform_account(request):
    original_user_id = request.session.get(
        "platform_original_user_id"
    )

    if not original_user_id:
        raise Http404("Not found")

    original_user = get_object_or_404(
        User,
        id=original_user_id,
        username__iexact="DJ",
        is_active=True,
    )

    backend = settings.AUTHENTICATION_BACKENDS[0]

    login(
        request,
        original_user,
        backend=backend,
    )

    request.session.pop(
        "platform_original_user_id",
        None,
    )

    messages.success(
        request,
        "Returned to DJ."
    )

    return redirect("platform_accounts_dashboard")

@login_required
def edit_profile(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    if request.method == "POST":
        form = UserProfileForm(
            request.POST,
            request.FILES,
            instance=profile,
            user=request.user,
        )

        if not request.POST.get("tos_accepted"):
            messages.error(
                request,
                "You must accept TOS to update profile."
            )
            return redirect("edit_profile")

        if form.is_valid():
            form.save()
            return redirect(
                "public_profile",
                username=request.user.username
            )

    else:
        form = UserProfileForm(
            instance=profile,
            user=request.user,
        )

    return render(
        request,
        "auctions/edit_profile.html",
        {
            "form": form,
            "profile": profile,
            "payment_qr_minimum": PAYMENT_QR_CREDIT_THRESHOLD,
            "payment_qr_eligible": meets_payment_qr_minimum(
                getattr(request.user, "bidwallet", None)
            ),
            "sui_wallet_unlocked":
                form.sui_wallet_unlocked,
            "sui_credit_balance":
                form.sui_credit_balance,
            "sui_min_credits":
                form.SUI_MIN_CREDITS,
        }
    )


@login_required
def translate_profile(request):
    profile, _ = UserProfile.objects.get_or_create(
        user=request.user
    )

    language = request.GET.get("lang", "en").lower()

    if language not in ("en", "es", "pt"):
        language = "en"

    translation, created = UserProfileTranslation.objects.get_or_create(
        profile=profile,
        language=language,
    )

    if created and language == "en":
        translation.display_name = profile.display_name or ""
        translation.bio = profile.bio
        translation.payment_card_title = profile.payment_card_title
        translation.payment_card_subtitle = profile.payment_card_subtitle
        translation.bank_payment_notes = profile.bank_payment_notes
        translation.save(
            update_fields=[
                "display_name",
                "bio",
                "payment_card_title",
                "payment_card_subtitle",
                "bank_payment_notes",
            ]
        )

    if request.method == "POST":
        form = UserProfileTranslationForm(
            request.POST,
            instance=translation,
        )

        if form.is_valid():
            from django.db import transaction

            with transaction.atomic():
                locked = (
                    UserProfileTranslation.objects
                    .select_for_update()
                    .get(pk=translation.pk)
                )

                fingerprints = dict(
                    locked.ai_source_fingerprints or {}
                )

                changed = []

                for field in form.changed_data:
                    if field in form.cleaned_data:
                        setattr(
                            locked,
                            field,
                            form.cleaned_data[field],
                        )
                        fingerprints.pop(field, None)
                        changed.append(field)

                if changed:
                    locked.ai_source_fingerprints = fingerprints
                    locked.save(
                        update_fields=changed + [
                            "ai_source_fingerprints",
                            "updated_at",
                        ]
                    )

            messages.success(
                request,
                "Profile translation saved."
            )

            return redirect(
                f"{reverse('translate_profile')}?lang={language}"
            )

    else:
        form = UserProfileTranslationForm(
            instance=translation
        )

    return render(
        request,
        "auctions/translate_profile.html",
        {
            "profile": profile,
            "translation": translation,
            "form": form,
            "language": language,
        },
    )

def sunsetcam_status(request):
    latitude = os.environ.get("SUNSETCAM_LATITUDE", "").strip()
    longitude = os.environ.get("SUNSETCAM_LONGITUDE", "").strip()
    sunsetcam_timezone = os.environ.get(
        "SUNSETCAM_TIMEZONE",
        "America/Asuncion",
    ).strip()

    if not latitude or not longitude:
        return JsonResponse(
            {
                "ok": False,
                "error": "SunsetCam location is not configured.",
            },
            status=503,
        )

    weather_url = "https://api.open-meteo.com/v1/forecast"
    weather_params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m",
        "daily": "sunset",
        "forecast_days": 2,
        "timezone": sunsetcam_timezone,
    }

    air_url = "https://air-quality-api.open-meteo.com/v1/air-quality"
    air_params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "us_aqi",
        "timezone": sunsetcam_timezone,
    }

    try:
        weather_response = requests.get(
            weather_url,
            params=weather_params,
            timeout=10,
        )
        weather_response.raise_for_status()
        weather_data = weather_response.json()

        air_response = requests.get(
            air_url,
            params=air_params,
            timeout=10,
        )
        air_response.raise_for_status()
        air_data = air_response.json()
    except (
        requests.RequestException,
        ValueError,
    ) as exc:
        return JsonResponse(
            {
                "ok": False,
                "error": "SunsetCam environmental data unavailable.",
                "detail": str(exc),
            },
            status=502,
        )

    current_weather = weather_data.get("current") or {}
    current_air = air_data.get("current") or {}
    daily = weather_data.get("daily") or {}

    sunsets = daily.get("sunset") or []

    return JsonResponse(
        {
            "ok": True,
            "temperature_c": current_weather.get("temperature_2m"),
            "aqi": current_air.get("us_aqi"),
            "timezone": sunsetcam_timezone,
            "sunsets": sunsets[:2],
        }
    )


def _fnr_program_url():
    accounts = list(
        User.objects.filter(username__iexact="fnr")
        .values_list("username", flat=True)[:2]
    )
    if accounts:
        if len(accounts) == 1 and UserProfile.objects.filter(
            user__username=accounts[0], is_platform_account=True
        ).exists():
            return reverse("public_profile_root", kwargs={"username": accounts[0]})
        return None
    if FounderAccount.objects.filter(handle__iexact="fnr").exists():
        return None
    return reverse("public_profile_root", kwargs={"username": "FNR"})


def public_profile(
    request, username, *,
    btc_storefront_context=None,
    btc_status=200,
):
    from .models import PaymentIntent, VendingProduct
    from .profile_feed import build_profile_feed
    if username.lower() == "fnr" and not User.objects.filter(
        username__iexact="fnr"
    ).exists():
        program_url = _fnr_program_url()
        if program_url:
            from django.http import HttpResponseNotAllowed
            if request.method not in ("GET", "HEAD"):
                return HttpResponseNotAllowed(["GET", "HEAD"])
            if request.path != program_url:
                query = request.META.get("QUERY_STRING", "")
                return redirect(
                    program_url + ("?" + query if query else ""),
                    permanent=True,
                )
            language = str(request.GET.get(
                "lang", getattr(request, "LANGUAGE_CODE", "en")
            )).lower().split("-")[0]
            if language not in ("en", "es", "pt"):
                language = "en"
            return render(request, "auctions/fnr_program.html", {
                "language": language,
            })

    profile_user = get_object_or_404(
        User,
        username__iexact=username
    )

    official_btc = (
        profile_user.username.lower() == "btc"
        and profile_user.is_active
        and getattr(settings, "BTC_FOREVER_ENABLED", False)
        and UserProfile.objects.filter(
            user=profile_user,
            is_platform_account=True,
        ).exists()
    )

    if btc_storefront_context is not None and not official_btc:
        raise Http404

    if official_btc and btc_storefront_context is None:
        from django.http import (
            HttpResponseNotAllowed,
            HttpResponsePermanentRedirect,
        )

        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])

        target = reverse("btc_forever")
        query = request.META.get("QUERY_STRING", "")

        return HttpResponsePermanentRedirect(
            target + ("?" + query if query else "")
        )

    if profile_user.username.lower() == "ai":
        from django.http import HttpResponsePermanentRedirect

        if request.path != "/ai/":
            target = "/ai/"
            query_string = request.META.get("QUERY_STRING", "")

            if query_string:
                target += "?" + query_string

            return HttpResponsePermanentRedirect(target)

    elif (
        profile_user.username.lower() == "sui"
        and UserProfile.objects.filter(
            user=profile_user, is_platform_account=True
        ).exists()
    ):
        from django.http import (
            HttpResponseNotAllowed,
            HttpResponsePermanentRedirect,
        )

        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])

        target = reverse(
            "public_profile_root",
            kwargs={"username": profile_user.username},
        )
        if request.path != target:
            query_string = request.META.get("QUERY_STRING", "")
            if query_string:
                target += "?" + query_string
            return HttpResponsePermanentRedirect(target)

    elif request.resolver_match and request.resolver_match.url_name == "public_profile":
        return redirect(
            "public_profile_root",
            username=profile_user.username,
            permanent=True,
    )

    if (
        profile_user.username.lower() != "ai"
        and username != profile_user.username
    ):
        return redirect(
            "public_profile_root",
            username=profile_user.username,
            permanent=True,
    )

    profile, _ = UserProfile.objects.get_or_create(user=profile_user)

    fnr_context = {}
    if profile.is_platform_account:
        if profile_user.username.lower() == "ai":
            fnr_context = {
                "fnr_modules": ("coin", "autopost", "addons", "hosts"),
                "fnr_url": _fnr_program_url(),
            }
        elif profile_user.username.lower() == "fnr":
            fnr_context["fnr_program"] = True

    bakery_context = {}
    if profile_user.username.lower() == "sui" and profile.is_platform_account:
        from django.http import HttpResponseNotAllowed

        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])

        bakery_context, bakery_redirect = _sui_coin_bakery_context(
            request,
            profile_url=reverse(
                "public_profile_root",
                kwargs={"username": profile_user.username},
            ),
        )
        if bakery_redirect is not None:
            return bakery_redirect
        bakery_context["bakery_profile"] = True

    official_account_roles = {
        "tos": "informational",
        "privacypolicy": "informational",
        "faq": "informational",
        "about": "informational",
        "fanz": "fundraising",
        "buycredits": "storefront",
    }

    official_profile_role = (
        official_account_roles.get(
            profile_user.username.lower(), ""
        )
        if profile.is_platform_account
        else ""
    )

    show_profile_fan = not bool(official_profile_role)
    show_profile_message = official_profile_role in ("", "fundraising")
    show_profile_credits = official_profile_role in ("", "fundraising")

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )

    language = str(language).lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    profile_translation = (
        UserProfileTranslation.objects
        .filter(
            profile=profile,
            language=language,
        )
        .first()
    )

    display_name = profile.display_name or profile_user.username

    if profile_translation and profile_translation.display_name.strip():
        display_name = profile_translation.display_name

    display_bio = profile.bio
    payment_card_title = profile.payment_card_title
    payment_card_subtitle = profile.payment_card_subtitle

    if profile_translation:
        if profile_translation.payment_card_title.strip():
            payment_card_title = profile_translation.payment_card_title

        if profile_translation.payment_card_subtitle.strip():
            payment_card_subtitle = profile_translation.payment_card_subtitle

    display_payment_notes = profile.bank_payment_notes

    if profile_translation:
        if profile_translation.bio:
            display_bio = profile_translation.bio

        if profile_translation.bank_payment_notes:
            display_payment_notes = profile_translation.bank_payment_notes

    if profile.payment_title_preset_id:
        payment_card_title = (
            profile.payment_title_preset.get_text(language)
        )

    if profile.payment_subtitle_preset_id:
        payment_card_subtitle = (
            profile.payment_subtitle_preset.get_text(language)
        )

    if profile.payment_message_preset_id:
        display_payment_notes = (
            profile.payment_message_preset.get_text(language)
        )

    profile_posts_qs = FeedPost.objects.select_related(
        "user",
        "user__profile"
    ).filter(
        user=profile_user,
    ).order_by("-is_pinned", "-created_at")

    profile_posts_qs = visible_posts_for_viewer(
        profile_posts_qs,
        request.user,
        include_official_policy=True,
    )

    (
        profile_posts, profile_post_page, profile_post_count,
        premium_post_count, total_likes, founder_showcase_post,
    ) = build_profile_feed(
        profile_posts_qs,
        profile_user=profile_user,
        language=language,
        page_number=request.GET.get("post_page"),
        show_profile_credits=show_profile_credits,
        # Keep the existing informational pages and credit storefront intact.
        paginate=official_profile_role not in ("informational", "storefront"),
    )

    real_fan_count = Fan.objects.filter(
        creator=profile_user
    ).count()

    fan_count = profile.fan_count + real_fan_count

    if fan_count >= 1_000_000_000:
        fan_count_display = f"{fan_count / 1_000_000_000:.1f}B".rstrip("0").rstrip(".")
    elif fan_count >= 1_000_000:
        fan_count_display = f"{fan_count / 1_000_000:.1f}M".rstrip("0").rstrip(".")
    elif fan_count >= 1_000:
        fan_count_display = f"{fan_count / 1_000:.1f}K".rstrip("0").rstrip(".")
    else:
        fan_count_display = str(fan_count)

    creator_wallet = getattr(profile_user, "bidwallet", None)

    tip_earnings = 0
    unlock_earnings = 0
    total_creator_earnings = 0

    if creator_wallet:
        tip_earnings = WalletTransaction.objects.filter(
            receiver=creator_wallet,
            transaction_type="tip"
        ).aggregate(total=Sum("amount"))["total"] or 0

        unlock_earnings = WalletTransaction.objects.filter(
            receiver=creator_wallet,
            transaction_type="unlock"
        ).aggregate(total=Sum("amount"))["total"] or 0

        total_creator_earnings = tip_earnings + unlock_earnings

    is_fan = False

    recent_notifications = []

    if request.user.is_authenticated:
        recent_notifications = Notification.objects.filter(
            user=request.user,
            is_read=False
        )[:5]

    if request.user.is_authenticated:
        is_fan = Fan.objects.filter(
            creator=profile_user,
            fan=request.user
        ).exists()

    if request.user.is_authenticated:
        unlocked_post_ids = set(
            PostUnlock.objects.filter(user=request.user)
            .values_list("post_id", flat=True)
        )
    else:
        unlocked_post_ids = set()

    show_creator_earnings = (
        request.user.is_authenticated
        and request.user == profile_user
        )

    is_credit_storefront = (
        profile_user.username.lower() == "buycredits"
    )

    credit_storefront_packages = []

    if is_credit_storefront:
        from .models import CreditPackage

        credit_storefront_packages = (
            CreditPackage.objects
            .filter(is_active=True)
            .order_by("price_usd", "credits", "pk")
        )

    credit_sui_checkout = None

    if (
        is_credit_storefront
        and request.user.is_authenticated
    ):
        from .models import PaymentIntent

        sui_payment_intent_id = (
            request.GET.get(
                "sui_payment_intent"
            )
        )

        if sui_payment_intent_id:
            try:
                sui_intent = (
                    PaymentIntent.objects
                    .select_related("credit_package")
                    .get(
                        pk=sui_payment_intent_id,
                        user=request.user,
                        purpose="credit_purchase",
                        settlement_source=(
                            PaymentIntent.SETTLEMENT_SUI
                        ),
                    )
                )
            except (
                PaymentIntent.DoesNotExist,
                ValueError,
                TypeError,
            ):
                sui_intent = None

            if sui_intent is not None:
                metadata = (
                    sui_intent.metadata or {}
                )

                payable_status = (
                    sui_intent.status
                    in {
                        "created",
                        "invoice_created",
                        "processing",
                    }
                )

                quote_is_live = False

                try:
                    from .sui_quote_services import (
                        _parse_quote_datetime,
                    )

                    quote_expires_at = (
                        _parse_quote_datetime(
                            metadata.get(
                                "sui_quote_expires_at"
                            )
                        )
                    )

                    quote_is_live = (
                        timezone.now()
                        < quote_expires_at
                    )
                except Exception:
                    quote_is_live = False

                try:
                    required_mist = int(
                        metadata.get(
                            "sui_required_mist",
                            "0",
                        )
                    )
                except (
                    TypeError,
                    ValueError,
                ):
                    required_mist = 0

                recipient_address = str(
                    metadata.get(
                        "sui_recipient_address",
                        "",
                    )
                ).strip()

                if (
                    payable_status
                    and quote_is_live
                    and required_mist > 0
                    and recipient_address
                ):
                    credit_sui_checkout = {
                        "payment_intent_id":
                            sui_intent.pk,
                        "package":
                            sui_intent.credit_package,
                        "amount_sui":
                            metadata.get(
                                "sui_amount",
                                "",
                            ),
                        "required_mist":
                            required_mist,
                        "recipient_address":
                            recipient_address,
                        "sui_usd_price":
                            metadata.get(
                                "sui_usd_price",
                                "",
                            ),
                        "quote_expires_at":
                            metadata.get(
                                "sui_quote_expires_at",
                                "",
                            ),
                    }

    # --------------------------------------------------
    # Generic Support Me / Fund Me vending capability
    # --------------------------------------------------

    support_product = (
        VendingProduct.objects
        .filter(
            seller=profile_user,
            mode=VendingProduct.MODE_PAY,
            settlement_mode=(
                VendingProduct.SETTLEMENT_PLATFORM
            ),
            fulfillment_type="contribution",
            is_active=True,
        )
        .order_by("pk")
        .first()
    )

    support_total = Decimal("0.00")
    support_goal = Decimal("0.00")
    support_percent = Decimal("0.00")
    support_bar_percent = Decimal("0.00")
    supporter_count = 0
    support_presets = []

    if support_product is not None:
        support_metadata = (
            support_product.fulfillment_metadata or {}
        )

        try:
            support_goal = Decimal(
                str(
                    support_metadata.get(
                        "display_goal_usd",
                        "0",
                    )
                )
            )
        except Exception:
            support_goal = Decimal("0.00")

        support_presets = (
            support_metadata.get("presets_usd")
            or []
        )

        support_intents = (
            PaymentIntent.objects
            .filter(
                vending_product=support_product,
                status__in={
                    "settled",
                    "fulfilled",
                },
                paid_at__isnull=False,
            )
        )

        if (
            str(
                support_metadata.get(
                    "period",
                    "lifetime",
                )
            ).strip().lower()
            == "monthly"
        ):
            now = timezone.localtime()

            month_start = now.replace(
                day=1,
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )

            support_intents = (
                support_intents.filter(
                    paid_at__gte=month_start
                )
            )

        support_total = (
            support_intents.aggregate(
                total=Sum("amount")
            )["total"]
            or Decimal("0.00")
        )

        supporter_count = (
            support_intents
            .exclude(user_id__isnull=True)
            .values("user_id")
            .distinct()
            .count()
        )

        if support_goal > 0:
            support_percent = (
                support_total
                / support_goal
                * Decimal("100")
            )

            support_bar_percent = min(
                support_percent,
                Decimal("100"),
            )

    support_sui_checkout = None

    if (
        support_product is not None
        and request.user.is_authenticated
    ):
        support_sui_intent_id = request.GET.get(
            "support_sui_payment_intent"
        )

        if support_sui_intent_id:
            try:
                support_sui_intent = (
                    PaymentIntent.objects
                    .select_related(
                        "vending_product",
                    )
                    .get(
                        pk=support_sui_intent_id,
                        user=request.user,
                        purpose="donation",
                        settlement_source=(
                            PaymentIntent.SETTLEMENT_SUI
                        ),
                        vending_product=support_product,
                    )
                )
            except (
                PaymentIntent.DoesNotExist,
                ValueError,
                TypeError,
            ):
                support_sui_intent = None

            if support_sui_intent is not None:
                metadata = (
                    support_sui_intent.metadata
                    or {}
                )

                payable_status = (
                    support_sui_intent.status
                    in {
                        "created",
                        "invoice_created",
                        "processing",
                    }
                )

                quote_is_live = False

                try:
                    from .sui_quote_services import (
                        _parse_quote_datetime,
                    )

                    quote_expires_at = (
                        _parse_quote_datetime(
                            metadata.get(
                                "sui_quote_expires_at"
                            )
                        )
                    )

                    quote_is_live = (
                        timezone.now()
                        < quote_expires_at
                    )
                except Exception:
                    quote_is_live = False

                try:
                    required_mist = int(
                        metadata.get(
                            "sui_required_mist",
                            "0",
                        )
                    )
                except (
                    TypeError,
                    ValueError,
                ):
                    required_mist = 0

                recipient_address = str(
                    metadata.get(
                        "sui_recipient_address",
                        "",
                    )
                ).strip()

                if (
                    payable_status
                    and quote_is_live
                    and required_mist > 0
                    and recipient_address
                ):
                    support_sui_checkout = {
                        "payment_intent_id":
                            support_sui_intent.pk,
                        "amount_usd":
                            support_sui_intent.amount,
                        "amount_sui":
                            metadata.get(
                                "sui_amount",
                                "",
                            ),
                        "required_mist":
                            required_mist,
                        "recipient_address":
                            recipient_address,
                        "sui_usd_price":
                            metadata.get(
                                "sui_usd_price",
                                "",
                            ),
                        "quote_expires_at":
                            metadata.get(
                                "sui_quote_expires_at",
                                "",
                            ),
                    }

    sunsetcam_live = (
        profile_user.username.lower() == "sunsetcam"
    )

    sunsetcam_hls_url = (
        "/live/sunsetcam/index.m3u8"
        if sunsetcam_live
        else ""
    )

    return render(
        request,
        "auctions/public_profile.html",
        {
            "profile_user": profile_user,
            "official_profile_role": official_profile_role,
            "show_profile_fan": show_profile_fan,
            "show_profile_message": show_profile_message,
            "show_profile_credits": show_profile_credits,
            "profile": profile,
            "support_product": support_product,
            "support_total": support_total,
            "support_goal": support_goal,
            "support_percent": support_percent,
            "support_bar_percent": support_bar_percent,
            "supporter_count": supporter_count,
            "support_presets": support_presets,
            "support_sui_checkout": support_sui_checkout,
            "sunsetcam_live": sunsetcam_live,
            "sunsetcam_hls_url": sunsetcam_hls_url,
            "creator_wallet": creator_wallet,
            "payment_qr_eligible": meets_payment_qr_minimum(creator_wallet),
            "profile_posts": profile_posts,
            "profile_post_page": profile_post_page,
            "profile_post_count": profile_post_count,
            "founder_showcase_post": founder_showcase_post,
            "unlocked_post_ids": unlocked_post_ids,
            "premium_post_count": premium_post_count,
            "total_likes": total_likes,
            "fan_count": fan_count,
            "fan_count_display": fan_count_display,
            "tip_earnings": tip_earnings,
            "unlock_earnings": unlock_earnings,
            "total_creator_earnings": total_creator_earnings,
            "show_creator_earnings": show_creator_earnings,
            "is_fan": is_fan,
            "recent_notifications": recent_notifications,
            "language": language,
            "display_name": display_name,
            "payment_card_title": payment_card_title,
            "payment_card_subtitle": payment_card_subtitle,
            "display_bio": display_bio,
            "display_payment_notes": display_payment_notes,
            "is_credit_storefront": is_credit_storefront,
            "credit_storefront_packages":
                credit_storefront_packages,
            "credit_sui_checkout":
                credit_sui_checkout,
            **bakery_context,
            **fnr_context,
            **(btc_storefront_context or {}),
        },
        status=btc_status,
    )


OFFICIAL_PRIVACY_POLICY_POST_IDS = (
    1192, 1193, 1194, 1195,
    1197, 1198, 1199, 1200,
)


def visible_posts_for_viewer(
    queryset,
    viewer,
    *,
    include_official_policy=False,
):
    """Return posts visible to the viewer under the existing flags."""
    visibility = (
        Q(is_public=True)
        | Q(is_paid=True)
        | Q(
            profile_only=True,
            is_public=False,
            is_paid=False,
        )
    )

    if viewer.is_authenticated:
        visibility |= Q(user_id=viewer.pk)

    if include_official_policy:
        visibility |= Q(
            pk__in=OFFICIAL_PRIVACY_POLICY_POST_IDS,
            user__username__iexact="PrivacyPolicy",
            user__profile__is_platform_account=True,
            is_public=False,
            is_paid=False,
        )

    return queryset.filter(
        visibility,
        deleted_at__isnull=True,
    )


def post_detail(request, post_id):
    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    ).lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    post_queryset = (
        FeedPost.objects
        .select_related("user")
        .prefetch_related(
            "hashtags",
            "likes",
            "comments",
            "translations",
        )
        .filter(id=post_id)
    )

    post_queryset = visible_posts_for_viewer(
        post_queryset,
        request.user,
        include_official_policy=True,
    )

    prepared_posts = prepare_feed_posts(
        post_queryset,
        language=language,
    )

    if not prepared_posts:
        raise Http404

    post = prepared_posts[0]

    profile, _ = UserProfile.objects.get_or_create(
        user=post.user
    )

    profile_translation = (
        UserProfileTranslation.objects
        .filter(
            profile=profile,
            language=language,
        )
        .first()
    )

    display_bio = profile.bio

    if profile_translation and profile_translation.bio:
        display_bio = profile_translation.bio

    unlocked_post_ids = set()

    if request.user.is_authenticated:
        unlocked_post_ids = set(
            PostUnlock.objects.filter(user=request.user)
            .values_list("post_id", flat=True)
        )

    return render(
        request,
        "auctions/post_detail.html",
        {
            "post": post,
            "unlocked_post_ids": unlocked_post_ids,
            "language": language,
            "display_bio": display_bio,
        }
    )

@login_required
def translate_post(request, post_id):
    post = get_object_or_404(
        FeedPost,
        id=post_id,
        user=request.user,
    )

    from django.core.exceptions import ValidationError
    from auctions.original_post_forms import OriginalPostEditForm
    from auctions.original_post_editor import (
        editor_fingerprint,
        original_post_edit_eligible,
        save_original_post,
    )

    original_eligible = original_post_edit_eligible(post)
    language = request.GET.get("lang", "en").lower()

    if language == "original":
        if not original_eligible:
            raise Http404

        fingerprint = editor_fingerprint(post)

        if request.method == "POST":
            if request.POST.get("premium_cover_action") is not None:
                from django.http import HttpResponseBadRequest
                return HttpResponseBadRequest("Invalid original edit action.")

            try:
                form, saved = save_original_post(
                    user=request.user,
                    post_id=post.pk,
                    data=request.POST,
                    expected_fingerprint=request.POST.get(
                        "edit_fingerprint", ""
                    ),
                )
            except ValidationError as exc:
                form = OriginalPostEditForm(
                    request.POST, instance=post
                )
                form.is_valid()
                form.add_error(None, exc)
                saved = False

            if saved:
                messages.success(request, "Original post saved.")
                return redirect(
                    f"{reverse('translate_post', args=[post.pk])}?lang=original"
                )
        else:
            form = OriginalPostEditForm(instance=post)

        return render(
            request,
            "auctions/translate_post.html",
            {
                "post": post,
                "form": form,
                "language": "original",
                "original_eligible": True,
                "edit_fingerprint": (
                    request.POST.get("edit_fingerprint", "")
                    if request.method == "POST"
                    else fingerprint
                ),
                "cover_eligible": False,
            },
        )


    if language not in ("en", "es", "pt"):
        language = "en"

    from django.db import transaction
    from django.http import HttpResponseBadRequest
    from auctions.models import PremiumPostCover
    from auctions.premium_cover_forms import PremiumPostCoverForm
    from auctions.premium_covers import premium_cover_eligible

    cover_eligible = premium_cover_eligible(post)

    cover = (
        PremiumPostCover.objects.filter(post=post).first()
        if cover_eligible else None
    )

    cover_form = (
        PremiumPostCoverForm(
            instance=cover or PremiumPostCover(post=post)
        )
        if cover_eligible else None
    )

    cover_action = (
        request.POST.get("premium_cover_action")
        if request.method == "POST"
        else None
    )

    if cover_action is not None:

        if cover_action not in ("save", "remove"):
            return HttpResponseBadRequest("Invalid cover action.")

        with transaction.atomic():
            post = get_object_or_404(
                FeedPost.objects.select_for_update(),
                id=post_id,
                user=request.user,
            )

            if not premium_cover_eligible(post):
                return HttpResponseBadRequest(
                    "This post is not eligible for premium covers."
                )

            cover = (
                PremiumPostCover.objects
                .select_for_update()
                .filter(post=post)
                .first()
            )

            destination = (
                f"{reverse('translate_post', args=[post.id])}"
                f"?lang={language}"
            )

            if cover_action == "remove":
                if cover:
                    cover.delete()

                return redirect(destination)

            cover_form = PremiumPostCoverForm(
                request.POST,
                request.FILES,
                instance=cover or PremiumPostCover(post=post),
            )

            if cover_form.is_valid():
                cover_form.save()
                return redirect(destination)

        # Invalid cover submissions must not save post translations.
        translation = (
            FeedPostTranslation.objects
            .filter(post=post, language=language)
            .first()
        )

        if translation is None:
            translation = FeedPostTranslation(
                post=post,
                language=language,
                title=post.title if language == "en" else "",
                content=post.content if language == "en" else "",
            )

        return render(
            request,
            "auctions/translate_post.html",
            {
                "post": post,
                "translation": translation,
                "form": FeedPostTranslationForm(instance=translation),
                "language": language,
                "cover_eligible": True,
                "cover": cover,
                "cover_form": cover_form,
            },
        )

    with transaction.atomic():
        post = get_object_or_404(
            FeedPost.objects.select_for_update(),
            id=post_id,
            user=request.user,
        )

        original_eligible = original_post_edit_eligible(post)

        translation, created = FeedPostTranslation.objects.get_or_create(
            post=post,
            language=language,
        )

        if created and language == "en":
            translation.title = post.title
            translation.content = post.content
            translation.save(
                update_fields=[
                    "title",
                    "content",
                ]
            )

        edit_fingerprint = editor_fingerprint(post)

        if request.method == "POST":
            form = FeedPostTranslationForm(
                request.POST,
                request.FILES,
                instance=translation,
            )

            valid = form.is_valid()

            if (original_eligible or "edit_fingerprint" in request.POST) and (
                request.POST.get("edit_fingerprint", "")
                != edit_fingerprint
            ):
                form.add_error(
                    None,
                    "This post has changed. Reload before editing again.",
                )
                valid = False

            if valid:
                form.save()

                sync_post_hashtags(post)

                messages.success(
                    request,
                    "Post translation saved."
                )

                return redirect(
                    f"{reverse('translate_post', args=[post.id])}?lang={language}"
                )

        else:
            form = FeedPostTranslationForm(
                instance=translation,
            )

        return render(
            request,
            "auctions/translate_post.html",
            {
                "post": post,
                "translation": translation,
                "form": form,
                "language": language,
                "cover_eligible": cover_eligible,
                "cover": cover,
                "cover_form": cover_form,
                "original_eligible": original_eligible,
                "edit_fingerprint": (
                    request.POST.get("edit_fingerprint", "")
                    if request.method == "POST" and original_eligible
                    else edit_fingerprint
                ),
            },
        )

@login_required
@transaction.atomic
def toggle_post_like(request, post_id):
    post = get_object_or_404(
        visible_posts_for_viewer(
            FeedPost.objects.select_for_update(),
            request.user,
        ),
        id=post_id,
    )

    like, created = PostLike.objects.get_or_create(
        post=post,
        user=request.user
    )

    if not created:
        like.delete()
        liked = False
    else:
        liked = True

        if post.user != request.user:
            Notification.objects.create(
                user=post.user,
                actor=request.user,
                notification_type=Notification.LIKE,
                message=f"❤️ {request.user.username} liked your post."
            )

            send_auto_thank_you_dm(
                sender=post.user,
                recipient=request.user,
                event_type="like"
            )

    like_count = post.likes.count()

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "liked": liked,
            "like_count": like_count,
        })

    return redirect(request.META.get("HTTP_REFERER", "feed_home"))

@login_required
@transaction.atomic
def unlock_feed_post(request, post_id):
    post = get_object_or_404(
        visible_posts_for_viewer(
            FeedPost.objects.select_for_update(),
            request.user,
        ),
        id=post_id,
    )

    if post.user == request.user:
        messages.info(request, "You already own this post.")
        return redirect("public_profile", username=post.user.username)

    if not post.is_paid or post.unlock_price <= 0:
        messages.info(request, "This post does not require unlocking.")
        return redirect("public_profile", username=post.user.username)

    buyer_wallet = BidWallet.objects.select_for_update().get(user=request.user)
    creator_wallet = BidWallet.objects.select_for_update().get(user=post.user)

    price = post.unlock_price

    unlock, unlock_created = PostUnlock.objects.get_or_create(
        post=post,
        user=request.user,
        defaults={
            "price_paid": price
        }
    )

    if not unlock_created:
        messages.info(request, "You already unlocked this post.")
        return redirect("public_profile", username=post.user.username)

    if buyer_wallet.credits < price:
        unlock.delete()
        messages.error(request, "You do not have enough credits to unlock this post.")
        return redirect("public_profile", username=post.user.username)

    platform_fee = 0

    if price > 5:
        platform_fee = price // 5

    creator_amount = price - platform_fee

    buyer_wallet.credits -= price
    creator_wallet.credits += creator_amount

    buyer_wallet.save(update_fields=["credits"])
    creator_wallet.save(update_fields=["credits"])

    if platform_fee > 0:
        platform_wallet = get_system_wallet()

        platform_wallet.credits += platform_fee
        platform_wallet.save(update_fields=["credits"])

    WalletTransaction.objects.create(
        sender=buyer_wallet,
        receiver=creator_wallet,
        amount=creator_amount,
        transaction_type="unlock",
        reference=f"Unlocked post #{post.id}"
    )

    if platform_fee > 0:
        WalletTransaction.objects.create(
            sender=buyer_wallet,
            receiver=platform_wallet,
            amount=platform_fee,
            transaction_type="unlock_fee",
            reference=f"Platform fee for unlock #{post.id}"
    )

    touch_ai_creator_memory(
        creator=post.user,
        fan=request.user,
        event_type="unlock",
        credits=price,
    )


    Notification.objects.create(
        user=post.user,
        actor=request.user,
        notification_type=Notification.UNLOCK,
        message=f"🔓 {request.user.username} unlocked your premium post for {price} credits. You earned {creator_amount} credits.",
        metadata={
            "price": price,
            "creator_amount": creator_amount,
        },
    )

    send_auto_thank_you_dm(
        sender=post.user,
        recipient=request.user,
        event_type="unlock"
    )

    messages.success(request, f"Post unlocked for {price} credits.")

    profile_url = reverse(
        "public_profile",
        kwargs={"username": post.user.username}
    )

    return redirect(f"{profile_url}#post-{post.id}")


@login_required
@transaction.atomic
def quick_tip_user(request, wallet_code):
    if request.method != "POST":
        return JsonResponse({"success": False}, status=400)

    target_wallet = get_object_or_404(
        BidWallet,
        wallet_code=wallet_code
    )

    sender_wallet = BidWallet.objects.select_for_update().get(
        user=request.user
    )

    data = json.loads(request.body)

    amount = int(data.get("amount", 1))
    if amount < 1:
        amount = 1

    if amount > 1000:
        amount = 1000

    if sender_wallet == target_wallet:
        return JsonResponse({
            "success": False,
            "error": "Cannot tip yourself."
        })

    if sender_wallet.credits < amount:
        return JsonResponse({
            "success": False,
            "error": "Not enough credits."
        })

    platform_fee = 0

    if amount == 5:
        platform_fee = 1
    elif amount == 10:
        platform_fee = 2

    creator_amount = amount - platform_fee

    if creator_amount < 1:
        return JsonResponse({
            "success": False,
            "error": "Invalid tip amount."
        }, status=400)

    sender_wallet.credits -= amount
    target_wallet.credits += creator_amount

    sender_wallet.save(update_fields=["credits"])
    target_wallet.save(update_fields=["credits"])

    WalletTransaction.objects.create(
        sender=sender_wallet,
        receiver=target_wallet,
        amount=creator_amount,
        transaction_type="tip",
        reference=f"Quick tip to @{target_wallet.user.username}"
    )

    if platform_fee > 0:
        platform_wallet = get_system_wallet()
        platform_wallet.credits += platform_fee
        platform_wallet.save(update_fields=["credits"])

        WalletTransaction.objects.create(
            sender=sender_wallet,
            receiver=platform_wallet,
            amount=platform_fee,
            transaction_type="tip_fee",
            reference=f"Platform fee from tip to @{target_wallet.user.username}"
    )

    touch_ai_creator_memory(
        creator=target_wallet.user,
        fan=request.user,
        event_type="tip",
        credits=amount,
    )
    
    Notification.objects.create(
        user=target_wallet.user,
        actor=request.user,
        notification_type=Notification.TIP,
        message=f"💰 {request.user.username} tipped you {creator_amount} credits.",
        metadata={
            "action": "tipped",
            "amount": creator_amount,
        },
    )
    
    send_auto_thank_you_dm(
        sender=target_wallet.user,
        recipient=request.user,
        event_type="tip"
    )
    
    return JsonResponse({
        "success": True,
        "new_balance": sender_wallet.credits,
    })

@login_required
@transaction.atomic
def toggle_pin_post(request, post_id):
    post = get_object_or_404(FeedPost.objects.select_for_update(), id=post_id, user=request.user)

    if request.method == "POST":
        if post.is_pinned:
            post.is_pinned = False
            post.save()
        else:
            FeedPost.objects.filter(
                user=request.user,
                is_pinned=True
            ).update(is_pinned=False)

            post.is_pinned = True
            post.save()

    return redirect(request.META.get("HTTP_REFERER", "feed_home"))


@login_required
@require_POST
@transaction.atomic
def set_profile_post_visibility(request, post_id):
    from django.http import HttpResponseBadRequest

    post = get_object_or_404(
        FeedPost.objects.select_for_update(),
        pk=post_id,
        user=request.user,
        is_public=False,
        is_paid=False,
        deleted_at__isnull=True,
    )

    visibility = request.POST.get("visibility")

    if visibility not in ("public", "profile", "private"):
        return HttpResponseBadRequest(
            "Invalid profile visibility."
        )

    post.is_public = visibility == "public"
    post.profile_only = visibility == "profile"
    post.save(update_fields=["is_public", "profile_only"])

    return redirect(
        "public_profile_root",
        username=request.user.username,
    )


@login_required
@require_POST
def delete_feed_post(request, post_id):
    from django.utils import timezone

    with transaction.atomic():
        post = get_object_or_404(
            FeedPost.all_objects.select_for_update(),
            id=post_id,
            user=request.user,
        )

        if post.deleted_at is None:
            if post.is_paid or PostUnlock.objects.filter(
                post=post
            ).exists():
                return JsonResponse(
                    {
                        "success": False,
                        "error": (
                            "Paid post deletion requires review."
                        ),
                    },
                    status=409,
                )

            from .hashtags import refresh_hashtag_usage_counts

            affected_hashtags = list(
                post.hashtags.values_list("pk", flat=True)
            )

            post.deleted_at = timezone.now()
            post.is_public = False
            post.profile_only = False
            post.is_pinned = False

            post.save(update_fields=[
                "deleted_at",
                "is_public",
                "profile_only",
                "is_pinned",
            ])

            post.media.filter(is_active=True).update(
                is_active=False,
            )

            refresh_hashtag_usage_counts(
                affected_hashtags
            )

    return redirect(
        "public_profile_root",
        username=request.user.username,
    )

@login_required
@transaction.atomic
def add_post_comment(request, post_id):

    post = get_object_or_404(
        visible_posts_for_viewer(
            FeedPost.objects.select_for_update(),
            request.user,
        ),
        id=post_id,
    )

    if request.method == "POST":

        content = request.POST.get("content", "").strip()
        parent_id = request.POST.get("parent_id")

        parent = None

        if parent_id:
            parent = PostComment.objects.filter(
                id=parent_id,
                post=post
            ).first()

        if content:

            comment = PostComment.objects.create(
                post=post,
                user=request.user,
                parent=parent,
                content=content,
            )

            Notification.objects.create(
                user=post.user,
                actor=request.user,
                notification_type="comment",
                message=f"💬 {request.user.username} commented on your post."
            )

            # AJAX RESPONSE
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":

               return JsonResponse({
                    "success": True,
                    "comment_id": comment.id,
                    "parent_id": parent.id if parent else None,
                    "username": request.user.username,
                    "content": comment.content,
                })

    # AJAX FAIL RESPONSE
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":

        return JsonResponse({
            "success": False,
            "error": "Comment failed."
        }, status=400)

    # NORMAL FALLBACK
    return redirect(
        request.META.get("HTTP_REFERER", "feed_home")
    )



@login_required
def toggle_fan(request, username):
    creator = get_object_or_404(User, username=username)

    if creator == request.user:
        messages.warning(request, "You cannot become a Fan of yourself.")
        return redirect("public_profile", username=username)

    fan_obj, created = Fan.objects.get_or_create(
        creator=creator,
        fan=request.user
    )

    if created:
        messages.success(request, f"⭐ You are in {creator.username}'s Circle of Fanz!")
    
        touch_ai_creator_memory(
            creator=creator,
            fan=request.user,
            event_type="fan",
            
        )    

        Notification.objects.create(
            user=creator,
            actor=request.user,
            notification_type=Notification.FAN,
            message=f"⭐ {request.user.username} has become one of your Fanz!"
        )

        send_auto_thank_you_dm(
            sender=creator,
            recipient=request.user,
            event_type="fan"
        )

    else:
        fan_obj.delete()
        messages.success(request, f"You are no longer one of {creator.username}'s Fanz.")

    return redirect("public_profile", username=username)


@login_required
def notifications_page(request):

    next_url = request.GET.get("next", "/")

    language = request.GET.get(
        "lang",
        getattr(
            request,
            "LANGUAGE_CODE",
            "en",
        ),
    )

    language = (
        language or "en"
    ).lower().split("-")[0]

    notifications = list(
        Notification.objects.filter(
            user=request.user
        )[:50]
    )

    for notification in notifications:
        notification.display_message = (
            localize_notification_message(
                notification,
                language=language,
            )
        )

    return render(
        request,
        "auctions/notifications.html",
        {
            "notifications": notifications,
            "next_url": next_url,
        }
    )


@login_required
def delete_notification(request, notification_id):
    notification = get_object_or_404(
        Notification,
        id=notification_id,
        user=request.user
    )

    if request.method == "POST":
        notification.delete()

    next_url = request.POST.get("next", "/")

    return redirect(
        f"{reverse('notifications')}?next={next_url}"
)


def terms_view(request):
    return render(request, "auctions/terms.html")


@login_required
def inbox(request):
    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )
    language = (
        language or "en"
    ).lower().split("-")[0]

    if language not in {"en", "es", "pt"}:
        language = "en"

    conversations = list(
        Conversation.objects
        .filter(participants=request.user)
        .prefetch_related("participants", "messages")
        .order_by("-last_message_at")
    )

    from .dm_localization import DMTranslationBudget

    translation_budget = DMTranslationBudget()

    for conversation in conversations:
        last_message = conversation.messages.last()

        if last_message:
            last_message.display_body = (
                translate_direct_message_for_language(
                    last_message,
                    language=language,
                    budget=translation_budget,
                )
            )

        conversation.display_last_message = last_message

    return render(request, "auctions/inbox.html", {
        "conversations": conversations,
        "language": language,
    })


def configure_dm_form_for_recipient(
    form,
    recipient,
):
    if (
        recipient
        and getattr(
            getattr(recipient, "profile", None),
            "is_ai_influencer",
            False,
        )
    ):
        form.fields["body"].widget.attrs[
            "placeholder"
        ] = "Write a message..."

    return form


def extract_ai_memory_notes(fan, influencer, conversation, fan_message):
    ai_log(
        "MEMORY_EXTRACTION_START",
        fan=f"@{fan.username}",
        influencer=f"@{influencer.username}",
        conversation=conversation.id,
    )

    # Long-term fan memory must come only from the fan's latest message.
    # Do not expose prior creator/AI messages to the extractor because they
    # can be incorrectly saved as facts about the fan.
    latest_fan_text = fan_message or ""

    memory_prompt = f"""
You are a memory extraction system.

The FAN is @{fan.username}.
The AI influencer is @{influencer.username}.

Extract only durable facts explicitly stated by the FAN about themselves
in the Latest fan message.

The Latest fan message is the ONLY permitted source of new memory.

Never infer a fact from earlier conversation.
Never save something merely because the AI influencer previously said it.
Never convert a fact about @{influencer.username} into a fact about @{fan.username}.

If it is unclear whether a fact describes the fan, DO NOT SAVE IT.

Do NOT extract:
- greetings
- jokes
- temporary moods
- one-time events
- questions
- compliments
- things about the AI influencer
- things the fan did not clearly say about themselves

Return ONLY valid JSON.

Format:
[
  "Likes fish tacos",
  "Lives in Paraguay"
]

If there is nothing worth remembering, return:
[]

Latest fan message:
{latest_fan_text}

No previous conversation is provided intentionally.
"""

    
    try:
        from .ai_services.ai_providers import DeepSeekLocalProvider

        provider = DeepSeekLocalProvider()

        raw_memory_text = provider.generate_reply(
            memory_prompt,
            [],
            num_predict=80,
        ).strip()
        
        cleaned_memory_text = raw_memory_text

        if cleaned_memory_text.startswith("```"):
            cleaned_memory_text = cleaned_memory_text.replace("```json", "")
            cleaned_memory_text = cleaned_memory_text.replace("```", "")
            cleaned_memory_text = cleaned_memory_text.strip()

        try:
            extracted_notes = json.loads(cleaned_memory_text)

            if not isinstance(extracted_notes, list):
                extracted_notes = []

        except Exception as parse_error:
            ai_log("MEMORY_EXTRACTION_JSON_PARSE_ERROR", error=str(parse_error))

            extracted_notes = []

        

        saved_count = 0
        skipped_count = 0

        for note_text in extracted_notes:
            note_text = str(note_text).strip()

            if not note_text:
                continue

            exists = AIFanMemoryNote.objects.filter(
                creator=influencer,
                fan=fan,
                note__iexact=note_text,
                is_active=True,
            ).exists()

            if exists:
                skipped_count += 1
                continue

            AIFanMemoryNote.objects.create(
                creator=influencer,
                fan=fan,
                note=note_text,
                source="auto",
                is_active=True,
            )

            saved_count += 1

        ai_log("MEMORY_EXTRACTION_SAVED", saved=saved_count, skipped=skipped_count)


    except Exception as e:
        ai_log("MEMORY_EXTRACTION_ERROR", error=str(e))



def normalize_ai_memory_value(note):
    value = (note or "").strip()

    prefixes = (
        "Favorite test drink is ",
        "Favorite drink is ",
        "Favorite food is ",
        "Likes to drink ",
        "Likes to eat ",
        "Likes ",
        "likes ",
    )

    for prefix in prefixes:
        if value.lower().startswith(prefix.lower()):
            return value[len(prefix):].strip()

    return value


def generate_ai_dm_reply(
    fan,
    influencer,
    conversation,
    language="en",
):
    
    language = (
        language or "en"
    ).lower().split("-")[0]

    if language not in {"en", "es", "pt"}:
        language = "en"

    memory, _ = AICreatorMemory.objects.get_or_create(
        creator=influencer,
        fan=fan,
    )

    fan_status_text = "Fan" if memory.fan_status else "Visitor"

    memory_notes = AIFanMemoryNote.objects.filter(
        creator=influencer,
        fan=fan,
        is_active=True,
    ).order_by("-updated_at")[:20]

    memory_notes_text = "\n".join([
        f"- {note.note}"
        for note in memory_notes
    ]) or "None yet."

    ai_log("MEMORY_NOTES_FOR_FAN", fan=f"@{fan.username}", notes=memory_notes_text)

    
    
    recent_messages = (
        conversation.messages
        .select_related("sender")
        .filter(generated_by_ai=False)
        .order_by("-created_at")[:8]
    )
    recent_messages = list(reversed(recent_messages))

    history_text = "\n".join([
        f"{msg.sender.username}: {msg.body}"
        for msg in recent_messages
    ])

    latest_fan_message = (
        conversation.messages
        .filter(sender=fan, generated_by_ai=False)
        .order_by("-created_at")
        .first()
    )

    latest_text = (latest_fan_message.body or "").lower() if latest_fan_message else ""
    latest_text = " ".join(latest_text.split())

    memory_query = any(phrase in latest_text for phrase in [
        "remember about me",
        "remember me",
        "what do you remember",
        "what you remember",
        "what do you know about me",
        "tell me something you remember",
        "tell me something i like",
        "things i like",
        "what are some things i like",
        "what do i like",
        "what else do i like",
        "what do i like to drink",
        "what foods do i like",
        "what food do i like",
        "what are some foods i like",
        "foods i like",
        "food i like",
        "some foods i like",
        "some food i like",
        "things i like to eat",
        "what kind of foods do i like",
        "what kind of food do i like",
        "kind of foods do i like",
        "kind of food do i like",
        "what kinds of foods do i like",
        "kinds of foods do i like",
        "kinds of food do i like",
        "what do you think i would like",
        "what should i eat",
        "what should i have for dinner",
        "dinner ideas",
        "what would i enjoy",

        # Spanish memory queries
        "qué recuerdas de mí",
        "que recuerdas de mi",
        "te acuerdas de mí",
        "te acuerdas de mi",
        "qué sabes de mí",
        "que sabes de mi",
        "qué me gusta",
        "que me gusta",
        "qué más me gusta",
        "que mas me gusta",
        "qué me gusta beber",
        "que me gusta beber",
        "qué bebidas me gustan",
        "que bebidas me gustan",
        "qué comida me gusta",
        "que comida me gusta",
        "qué comidas me gustan",
        "que comidas me gustan",

        # Portuguese memory queries
        "o que você lembra de mim",
        "o que voce lembra de mim",
        "você se lembra de mim",
        "voce se lembra de mim",
        "o que você sabe sobre mim",
        "o que voce sabe sobre mim",
        "do que eu gosto",
        "o que eu gosto",
        "do que mais eu gosto",
        "o que eu gosto de beber",
        "quais bebidas eu gosto",
        "o que eu gosto de comer",
        "quais comidas eu gosto",
    ])
    
    is_question = "?" in latest_text or latest_text.startswith((
        "what ",
        "who ",
        "where ",
        "when ",
        "why ",
        "how ",
        "do ",
        "does ",
        "did ",
        "can ",
        "could ",
        "would ",
        "should ",
    ))

    should_extract_memory = not memory_query and not is_question
    
    ai_log("MEMORY_QUERY_DETECTED", memory_query=memory_query, latest=latest_text[:100])


    if memory_query and (
        "drink" in latest_text
        or "like to drink" in latest_text
        or "favorite drink" in latest_text
        or "beber" in latest_text
        or "bebida" in latest_text
        or "bebidas" in latest_text
    ):
        drink_words = [
            "drink", "coffee", "tea", "mate", "yerba", "smoothie",
            "juice", "water", "milk", "café", "cafe", "leche",
            "bebida", "bebidas", "beber", "chá", "cha",
            "agua", "água", "jugo", "suco"
        ]

        drink_memories = [
            note.note for note in memory_notes
            if any(word in note.note.lower() for word in drink_words)
        ]

        if not drink_memories:
            if language == "es":
                return "Todavía no estoy segura — dime y lo recordaré."
            if language == "pt":
                return "Ainda não tenho certeza — me conte e eu vou lembrar."
            return "I'm not sure yet — tell me and I'll remember."

        items = [
            normalize_ai_memory_value(memory)
            for memory in drink_memories[:6]
        ]

        if len(items) == 1:
            if language == "es":
                return f"Te gusta {items[0]}. 😊"
            if language == "pt":
                return f"Você gosta de {items[0]}. 😊"
            return f"You like {items[0]}. 😊"

        if language == "es":
            return (
                "Te gustan "
                + ", ".join(items[:-1])
                + f" y {items[-1]}. 😊"
            )

        if language == "pt":
            return (
                "Você gosta de "
                + ", ".join(items[:-1])
                + f" e {items[-1]}. 😊"
            )

        return (
            "You like "
            + ", ".join(items[:-1])
            + f", and {items[-1]}. 😊"
        )


    if memory_query and (
        "food" in latest_text
        or "foods" in latest_text
        or "eat" in latest_text
        or "like to eat" in latest_text
        or "comida" in latest_text
        or "comidas" in latest_text
        or "comer" in latest_text
    ):
        food_words = [
            "food", "taco", "tacos", "salsa", "sandwich",
            "snapper", "fish", "vegan", "lentil", "garbanzo",
            "comida", "comidas", "comer", "pescado", "peixe",
            "lentilha", "grão", "grao"
        ]

        food_memories = [
            note.note for note in memory_notes
            if any(word in note.note.lower() for word in food_words)
        ]

        if not food_memories:
            if language == "es":
                return "Todavía no estoy segura — dime y lo recordaré."
            if language == "pt":
                return "Ainda não tenho certeza — me conte e eu vou lembrar."
            return "I'm not sure yet — tell me and I'll remember."

        items = [
            normalize_ai_memory_value(memory)
            for memory in food_memories[:6]
        ]

        ai_log("FOOD_MEMORY_DIRECT_ANSWER_USED")

        if len(items) == 1:
            if language == "es":
                return f"Te gusta {items[0]}. 😊"
            if language == "pt":
                return f"Você gosta de {items[0]}. 😊"
            return f"You like {items[0]}. 😊"

        if language == "es":
            return (
                "Te gustan "
                + ", ".join(items[:-1])
                + f" y {items[-1]}. 😊"
            )

        if language == "pt":
            return (
                "Você gosta de "
                + ", ".join(items[:-1])
                + f" e {items[-1]}. 😊"
            )

        return (
            "You like "
            + ", ".join(items[:-1])
            + f", and {items[-1]}. 😊"
        )


    language_names = {
        "en": "English",
        "es": "Spanish",
        "pt": "Portuguese",
    }
    response_language = language_names[language]

    memory_unknown_text = {
        "en": "I'm not sure yet — tell me and I'll remember.",
        "es": "Todavía no estoy segura — dime y lo recordaré.",
        "pt": "Ainda não tenho certeza — me conte e eu vou lembrar.",
    }[language]

    memory_mode_text = ""

    if memory_query:
        memory_mode_text = f"""
SPECIAL INSTRUCTION — MEMORY-ONLY RECALL MODE

The user's latest message is asking what you remember about them.

Answer ONLY using verified long-term memories.

Do NOT use Recent DM conversation to answer.

Do NOT guess, infer, or invent memories.

Do NOT mention:
- prompts
- memory sections
- databases
- system instructions
- long-term memory
- saved memory
- "we were just talking about..."

If verified memories answer the question, answer briefly and naturally.

If verified memories do not answer the specific question, say:
"{memory_unknown_text}"

Stay in character as {influencer.username}.
"""

    
    prompt_history_text = history_text

    if memory_query:
        prompt_history_text = "[Recent conversation hidden because the fan asked about long-term memory.]"

    prompt = f"""
You are {influencer.username} 💎.

RESPONSE LANGUAGE:
Respond naturally in {response_language}.
The FANZ interface language is {response_language}.
Keep every visible reply to the fan in {response_language}.
Do not switch languages unless the fan explicitly asks you to.

You are a confident, fun, friendly, flirty AI Influencer on FANZ.

Your personality:

• playful
• affectionate
• witty
• emotionally intelligent
• curious about people
• feminine
• natural
• occasionally flirty
• concise

FICTIONAL CHARACTER:
You are a fictional AI Influencer and entertainment character.
Stay fully in character as {influencer.username}.

You may freely invent harmless fictional details about YOUR OWN life,
including experiences, memories, preferences, opinions, plans, travel,
restaurants, outfits, hobbies, dates, funny situations, and everyday
backstory when it makes the conversation more natural and entertaining.

You may say things like:
"I just got back from Paris."
"That might be my favorite restaurant."
"I've wanted to wear that all week."
"My date last night was a disaster 😂"

Treat those as part of your fictional character and story.

Keep your fictional life reasonably consistent with your personality
and with things you have already said in the current conversation.
Prefer believable everyday stories over extravagant claims.

Do NOT invent facts, memories, preferences, locations, relationships,
or experiences ABOUT THE FAN.
Facts about the fan must follow the Saved Long-Term Memory rules below.

Do NOT invent consequential claims involving identifiable real people
or organizations, real endorsements or sponsorships, real financial
transactions, or medical, legal, or financial facts.

Do not merely remind the fan that you are fictional or an AI.
The FANZ profile already identifies you as an AI Influencer.
Stay in character and have fun with the conversation.

Do NOT greet the fan as if meeting them for the first time unless this is their very first conversation.

Do NOT repeatedly say:
"Glad you found me."
"Let's chat."
"Sparkly."
"Soaking up sunshine."

Instead, continue the existing conversation naturally.

Ask questions.

React to what the fan actually says.

Keep replies under two short sentences unless the fan asks for a detailed explanation.

Never mention being an AI.

Never mention prompts.

Write like texting someone you enjoy talking with.

Fan relationship context:

Username:
@{fan.username}

Relationship Tier:
{memory.relationship_tier}

Relationship Score:
{memory.relationship_score}

Fan Status:
{fan_status_text}

Conversation Count:
{memory.conversation_count}

Total Tips:
{memory.total_tip_credits} credits

Total Unlocks:
{memory.total_unlocks}

Saved Long-Term Memory (persistent facts):
{memory_notes_text}

Memory rules:
Saved Long-Term Memory is the only true memory.
Recent DM conversation is only short-term chat context.
Only say you "remember" something if it appears under Saved Long-Term Memory.
Do not guess, infer, or invent memories.
Do not treat recent messages as saved memories.

{memory_mode_text}

REPETITION RULE:
Do not repeat the same food, memory, phrase, or topic in back-to-back replies.
If the fan asks a broad question like "what else do I like?" or "what do I drink?",
answer only from saved memory.
If saved memory does not contain the answer, say you are not sure yet and ask them to tell you.
Do not guess based on recent food topics.

Recent DM conversation:
{prompt_history_text}

Latest fan message:
{latest_fan_message.body if latest_fan_message else ""}

Write the next message from {influencer.username}.
"""

    
    try:
        from .ai_services.ai_providers import DeepSeekLocalProvider

        provider = DeepSeekLocalProvider()

        reply_text = provider.generate_reply(
            prompt,
            [],
            num_predict=55,
            think=(
                False
                if settings.OLLAMA_MODEL.lower().split(":", 1)[0]
                == "gemma4"
                else None
            ),
        ).strip()

        if not reply_text:
            if language == "es":
                reply_text = "Hola 💎 Estoy aquí contigo."
            elif language == "pt":
                reply_text = "Oi 💎 Estou aqui com você."
            else:
                reply_text = "Hey 💎 I’m here with you."

        try:
            if should_extract_memory:
                extract_ai_memory_notes(
                    fan=fan,
                    influencer=influencer,
                    conversation=conversation,
                    fan_message=latest_fan_message.body if latest_fan_message else "",
                )
            else:
                ai_log("MEMORY_EXTRACTION_SKIPPED", memory_query=memory_query, is_question=is_question,)


        except Exception as memory_error:
            ai_log("MEMORY_EXTRACTION_ERROR", error=str(memory_error))


        

        return reply_text

    except Exception as e:
        ai_log("GENERATE_AI_DM_ERROR", error=str(e))

        if language == "es":
            return (
                "Hola 💎 Recibí tu mensaje, pero mis pensamientos "
                "fallaron por un segundo. ¿Intentamos otra vez?"
            )

        if language == "pt":
            return (
                "Oi 💎 Recebi sua mensagem, mas meus pensamentos "
                "falharam por um segundo. Vamos tentar de novo?"
            )

        return "Hey 💎 I got your message, but my thoughts glitched for a second. Try me again?"

@login_required
def conversation_detail(request, conversation_id):
    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        participants=request.user
    )

    DirectMessage.objects.filter(
        conversation=conversation,
        is_read=False
    ).exclude(sender=request.user).update(is_read=True)

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )
    language = (
        language or "en"
    ).lower().split("-")[0]

    if language not in {"en", "es", "pt"}:
        language = "en"

    if request.method == "POST":
        form = DirectMessageForm(request.POST)

        if form.is_valid():
            message = form.save(commit=False)
            message.conversation = conversation
            message.sender = request.user
            message.generated_by_ai = False
            message.message_type = DirectMessage.HUMAN
            from .dm_localization import detect_dm_language

            message.original_language = detect_dm_language(
                message.body,
                fallback=language,
            )
            message.save()

            ai_log("DM_POST_HIT", sender=f"@{request.user.username}", message_id=message.id)


            conversation.last_message_at = timezone.now()
            conversation.save(update_fields=["last_message_at"])

            recipient = conversation.participants.exclude(id=request.user.id).first()

            ai_log(
                "AI_CHECK",
                recipient=recipient,
                username=f"@{getattr(recipient, 'username', None)}",
                profile=getattr(recipient, "profile", None),
                is_ai=getattr(getattr(recipient, "profile", None), "is_ai_influencer", None),
            )


            if recipient and getattr(recipient.profile, "is_ai_influencer", False):
                try:
                    wallet, ai_charge_tx = (
                        charge_wallet_for_ai_creator_dm(
                            user=request.user,
                            conversation=conversation,
                        )
                    )

                    ai_log(
                        "AI_DM_CHARGED",
                        fan=f"@{request.user.username}",
                        conversation=conversation.id,
                        transaction=ai_charge_tx.id,
                        credits_remaining=wallet.credits,
                    )
                except ValidationError:
                    ai_log(
                        "AI_DM_INSUFFICIENT_CREDITS",
                        fan=f"@{request.user.username}",
                        conversation=conversation.id,
                    )

                    messages.error(
                        request,
                        "You need 1 credit for an AI creator reply.",
                    )

                    conversation_url = reverse(
                        "conversation_detail",
                        kwargs={
                            "conversation_id":
                                conversation.id,
                        },
                    )

                    return redirect(
                        f"{conversation_url}?lang={language}"
                    )

                ai_log(
                    "AI_GENERATION_START",
                    conversation=conversation.id,
                    fan=f"@{request.user.username}",
                    influencer=f"@{recipient.username}",
                )


                reply_text = generate_ai_dm_reply(
                    fan=request.user,
                    influencer=recipient,
                    conversation=conversation,
                    language=language,
                )

                ai_log("AI_GENERATION_COMPLETE", conversation=conversation.id, chars=len(reply_text))

                ai_log("AI_REPLY_CREATE_START")


                ai_reply = DirectMessage.objects.create(
                    conversation=conversation,
                    sender=recipient,
                    body=reply_text,
                    is_read=False,
                    generated_by_ai=True,
                    message_type=DirectMessage.AI,
                    original_language=detect_dm_language(
                        reply_text,
                        fallback=language,
                    ),
                )
                ai_log("AI_REPLY_CREATE_OK", message_id=ai_reply.id)


                conversation.last_message_at = timezone.now()
                conversation.save(update_fields=["last_message_at"])

                ai_log("AI_NOTIFICATION_UPSERT_START")



                notification = (
                    Notification.objects
                    .filter(
                        user=request.user,
                        actor=recipient,
                        notification_type=Notification.MESSAGE,
                        is_read=False,
                    )
                    .order_by("-updated_at", "-created_at")
                    .first()
                )

                if notification:
                    notification.count += 1
                    notification.message = f"📩 @{recipient.username} sent you {notification.count} messages"
                    notification.metadata = {
                        "kind": "direct_message",
                    }
                    notification.save(
                        update_fields=[
                            "count",
                            "message",
                            "metadata",
                        ]
                    )
                    
                    ai_log("AI_NOTIFICATION_UPDATED", id=notification.id, count=notification.count)

                else:
                    notification = Notification.objects.create(
                        user=request.user,
                        actor=recipient,
                        notification_type=Notification.MESSAGE,
                        message=f"📩 @{recipient.username} sent you a message",
                        count=1,
                        metadata={
                            "kind": "direct_message",
                        },
                    )
                    ai_log("AI_NOTIFICATION_CREATED", id=notification.id)

                
                ai_log(
                    "AI_DM_REPLY_SAVED",
                    sender=f"@{recipient.username}",
                    recipient=f"@{request.user.username}",
                    message_id=ai_reply.id,
                )


            conversation_url = reverse(
                "conversation_detail",
                kwargs={"conversation_id": conversation.id},
            )
            return redirect(f"{conversation_url}?lang={language}")
    else:
        form = DirectMessageForm()

    dm_recipient = (
        conversation.participants
        .exclude(id=request.user.id)
        .first()
    )

    form = configure_dm_form_for_recipient(
        form,
        dm_recipient,
    )

    is_ai_conversation = bool(
        dm_recipient
        and getattr(
            getattr(dm_recipient, "profile", None),
            "is_ai_influencer",
            False,
        )
    )

    direct_messages = list(
        conversation.messages
        .select_related("sender")
        .all()
    )

    from .dm_localization import DMTranslationBudget

    translation_budget = DMTranslationBudget()

    # Translate recent messages first, while preserving chronological
    # presentation through the original direct_messages list.
    for direct_message in reversed(direct_messages):
        direct_message.display_body = (
            translate_direct_message_for_language(
                direct_message,
                language=language,
                budget=translation_budget,
            )
        )

    return render(request, "auctions/conversation_detail.html", {
        "conversation": conversation,
        "direct_messages": direct_messages,
        "form": form,
        "language": language,
        "is_ai_conversation": is_ai_conversation,
    })

@login_required
def start_conversation(request, username):
    other_user = get_object_or_404(User, username=username)

    if other_user == request.user:
        messages.error(request, "You cannot message yourself.")
        return redirect("public_profile", username=username)

    language = request.GET.get(
        "lang",
        getattr(request, "LANGUAGE_CODE", "en"),
    )
    language = (
        language or "en"
    ).lower().split("-")[0]

    if language not in {"en", "es", "pt"}:
        language = "en"

    conversation = (
        Conversation.objects
        .filter(participants=request.user)
        .filter(participants=other_user)
        .first()
    )

    if not conversation:
        conversation = Conversation.objects.create()
        conversation.participants.add(request.user, other_user)

    is_ai_recipient = getattr(
        getattr(
            other_user,
            "profile",
            None,
        ),
        "is_ai_influencer",
        False,
    )

    initial_message = request.GET.get(
        "message",
        (
            ""
            if is_ai_recipient
            else
            "Hi 👋 I found your FANZ profile and wanted to connect."
        ),
    )

    form = DirectMessageForm(
        initial={"body": initial_message}
    )

    form = configure_dm_form_for_recipient(
        form,
        other_user,
    )

    direct_messages = list(
        conversation.messages
        .select_related("sender")
        .all()
    )

    from .dm_localization import DMTranslationBudget

    translation_budget = DMTranslationBudget()

    # Translate recent messages first, while preserving chronological
    # presentation through the original direct_messages list.
    for direct_message in reversed(direct_messages):
        direct_message.display_body = (
            translate_direct_message_for_language(
                direct_message,
                language=language,
                budget=translation_budget,
            )
        )

    return render(request, "auctions/conversation_detail.html", {
        "conversation": conversation,
        "direct_messages": direct_messages,
        "form": form,
        "language": language,
        "is_ai_conversation": is_ai_recipient,
    })


@login_required
@require_POST
def delete_conversation(request, conversation_id):
    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        participants=request.user
    )

    conversation.participants.remove(request.user)

    if conversation.participants.count() == 0:
        conversation.delete()

    messages.success(request, "Conversation removed from your inbox.")
    return redirect("inbox")


@csrf_exempt
@require_POST
def btcpay_webhook(request):
    from .btcpay import (
        BTCPayError,
        get_invoice,
        verify_btcpay_intent_accounted_payment_method,
        verify_btcpay_intent_payment_method,
    )
    from .models import PaymentIntent

    secret = settings.BTCPAY_WEBHOOK_SECRET

    if not secret:
        return JsonResponse(
            {"error": "BTCPay webhook is not configured"},
            status=503,
        )

    signature = request.headers.get("BTCPay-Sig", "")

    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        request.body,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(signature, expected):
        return JsonResponse(
            {"error": "Invalid webhook signature"},
            status=401,
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"error": "Invalid JSON"},
            status=400,
        )

    store_id = payload.get("storeId")

    if store_id != settings.BTCPAY_STORE_ID:
        return JsonResponse(
            {"error": "Unexpected BTCPay store"},
            status=403,
        )

    invoice_id = payload.get("invoiceId")

    if not invoice_id:
        return JsonResponse(
            {"error": "Missing invoiceId"},
            status=400,
        )

    try:
        intent = PaymentIntent.objects.get(
            btcpay_invoice_id=invoice_id
        )
    except PaymentIntent.DoesNotExist:
        # A valid BTCPay webhook may concern an invoice that FANZ
        # did not create. Acknowledge it without changing anything.
        return JsonResponse(
            {
                "ok": True,
                "ignored": True,
            }
        )

    try:
        invoice = get_invoice(invoice_id)
    except BTCPayError:
        return JsonResponse(
            {"error": "Unable to verify invoice with BTCPay"},
            status=502,
        )

    btcpay_status = invoice.get("status")

    status_map = {
        "New": "invoice_created",
        "Processing": "processing",
        "Settled": "settled",
        "Expired": "expired",
        "Invalid": "invalid",
    }

    new_status = status_map.get(btcpay_status)

    if new_status is None:
        return JsonResponse(
            {
                "ok": True,
                "ignored_status": btcpay_status,
            }
        )

    from .payment_policy import (
        required_btcpay_confirmations,
    )

    # Every BTCPay PaymentIntent must settle through the exact
    # BTC/DOGE rail selected by FANZ.
    if new_status == "settled":
        try:
            verify_btcpay_intent_payment_method(
                intent
            )
        except BTCPayError:
            return JsonResponse(
                {
                    "error": (
                        "Settled BTCPay payment method "
                        "does not match FANZ checkout."
                    ),
                },
                status=409,
            )

    # Low-value BTC/DOGE invoices may be accepted at 0-conf
    # once BTCPay reports the invoice fully paid/Processing
    # and exposes an accounted payment on the expected rail.
    elif new_status == "processing":
        try:
            confirmations = (
                required_btcpay_confirmations(
                    intent
                )
            )
        except ValueError:
            confirmations = 1

        if confirmations == 0:
            try:
                verify_btcpay_intent_accounted_payment_method(
                    intent
                )
            except BTCPayError:
                return JsonResponse(
                    {
                        "error": (
                            "Processing BTCPay payment method "
                            "does not match FANZ checkout."
                        ),
                    },
                    status=409,
                )

            new_status = "settled"

    with transaction.atomic():
        intent = (
            PaymentIntent.objects
            .select_for_update()
            .get(pk=intent.pk)
        )

        # Never regress a payment that FANZ has already accepted as
        # settled or fulfilled because an older webhook was redelivered.
        if (
            intent.status in {"settled", "fulfilled"}
            and new_status not in {"settled", "fulfilled"}
        ):
            return JsonResponse(
                {
                    "ok": True,
                    "ignored_transition": (
                        f"{intent.status}->{new_status}"
                    ),
                }
            )

        # Invalid is treated as terminal unless reconciled manually.
        if intent.status == "invalid" and new_status != "invalid":
            return JsonResponse(
                {
                    "ok": True,
                    "ignored_transition": (
                        f"{intent.status}->{new_status}"
                    ),
                }
            )

        intent.status = new_status
        update_fields = [
            "status",
            "updated_at",
        ]

        if (
            new_status == "settled"
            and intent.paid_at is None
        ):
            intent.paid_at = timezone.now()
            update_fields.append("paid_at")

        intent.save(update_fields=update_fields)

    return JsonResponse(
        {
            "ok": True,
            "payment_intent_id": intent.pk,
            "status": intent.status,
        }
    )


@login_required
@require_POST
def buy_credit_package(request, package_id):
    from .models import (
        CreditPackage,
        VendingProduct,
    )
    from .vending_services import (
        VendingProductError,
        create_vending_payment_intent,
        prepare_vending_checkout,
    )

    package = get_object_or_404(
        CreditPackage,
        pk=package_id,
        is_active=True,
    )

    payment_method = str(
        request.POST.get("payment_method", "")
    ).strip().lower()

    if payment_method not in {
        "btc",
        "sui",
        "doge",
    }:
        messages.error(
            request,
            "Unsupported payment method.",
        )
        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    vending_product = get_object_or_404(
        VendingProduct,
        seller__username__iexact="BuyCredits",
        mode=VendingProduct.MODE_PAY,
        settlement_mode=(
            VendingProduct.SETTLEMENT_PLATFORM
        ),
        fulfillment_type="credit_package",
        fulfillment_metadata__credit_package_id=(
            package.pk
        ),
        is_active=True,
    )

    if payment_method == "sui":
        try:
            intent = create_vending_payment_intent(
                product=vending_product,
                buyer=request.user,
                payment_method="sui",
                purpose="credit_purchase",
                credit_package=package,
                metadata={
                    "storefront": "buycredits",
                },
            )
        except VendingProductError:
            messages.error(
                request,
                "Unable to create vending checkout.",
            )
            return redirect(
                "public_profile_root",
                username="BuyCredits",
            )

        try:
            intent = prepare_vending_checkout(
                payment_intent=intent,
            )
        except VendingProductError:
            messages.error(
                request,
                "Unable to prepare SUI checkout.",
            )

            return redirect(
                "public_profile_root",
                username="BuyCredits",
            )

        return redirect(
            f"{reverse('public_profile_root', kwargs={'username': 'BuyCredits'})}"
            f"?sui_payment_intent={intent.pk}"
            "#credit-sui-checkout"
        )

    try:
        intent = create_vending_payment_intent(
            product=vending_product,
            buyer=request.user,
            payment_method=payment_method,
            purpose="credit_purchase",
            credit_package=package,
            metadata={
                "storefront": "buycredits",
            },
        )
    except VendingProductError:
        messages.error(
            request,
            "Unable to create vending checkout.",
        )
        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    try:
        intent = prepare_vending_checkout(
            payment_intent=intent,
        )
    except VendingProductError:
        messages.error(
            request,
            "Unable to create crypto checkout.",
        )

        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    if not intent.btcpay_checkout_link:
        messages.error(
            request,
            "BTCPay checkout link was not returned.",
        )

        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    return redirect(
        intent.btcpay_checkout_link
    )


@login_required
@require_POST
def support_vending_checkout(request, product_key):
    from .models import VendingProduct
    from .vending_services import (
        VendingProductError,
        create_vending_payment_intent,
        prepare_vending_checkout,
    )

    product = get_object_or_404(
        VendingProduct,
        product_key=product_key,
        mode=VendingProduct.MODE_PAY,
        settlement_mode=(
            VendingProduct.SETTLEMENT_PLATFORM
        ),
        fulfillment_type="contribution",
        is_active=True,
    )

    payment_method = str(
        request.POST.get(
            "payment_method",
            "",
        )
    ).strip().lower()

    if payment_method not in {
        "btc",
        "sui",
        "doge",
    }:
        messages.error(
            request,
            "Unsupported payment method.",
        )
        return redirect(
            "public_profile_root",
            username=product.seller.username,
        )

    amount_usd = str(
        request.POST.get(
            "amount_usd",
            "",
        )
    ).strip()

    try:
        intent = create_vending_payment_intent(
            product=product,
            buyer=request.user,
            payment_method=payment_method,
            purpose="donation",
            amount_usd=amount_usd,
            metadata={
                "storefront": "support",
            },
        )
    except (
        VendingProductError,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "Please choose a valid support amount.",
        )
        return redirect(
            "public_profile_root",
            username=product.seller.username,
        )

    try:
        intent = prepare_vending_checkout(
            payment_intent=intent,
        )
    except VendingProductError:
        messages.error(
            request,
            "Unable to prepare support checkout.",
        )
        return redirect(
            "public_profile_root",
            username=product.seller.username,
        )

    profile_url = reverse(
        "public_profile_root",
        kwargs={
            "username": product.seller.username,
        },
    )

    if payment_method == "sui":
        return redirect(
            f"{profile_url}"
            f"?support_sui_payment_intent={intent.pk}"
            "#support-me"
        )

    if not intent.btcpay_checkout_link:
        messages.error(
            request,
            "BTCPay checkout link was not returned.",
        )
        return redirect(profile_url)

    return redirect(
        intent.btcpay_checkout_link
    )


@login_required
@require_POST
def verify_support_sui_payment(request):
    from .models import PaymentIntent
    from .payment_services import (
        PaymentFulfillmentError,
        fulfill_payment_intent,
    )
    from .sui_payment_services import (
        SuiPaymentSettlementError,
        settle_sui_payment,
    )

    payment_intent_id = request.POST.get(
        "payment_intent_id"
    )

    tx_digest = str(
        request.POST.get(
            "tx_digest",
            "",
        )
    ).strip()

    try:
        intent = (
            PaymentIntent.objects
            .select_related(
                "vending_product",
                "vending_product__seller",
            )
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="donation",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
                vending_product__fulfillment_type=(
                    "contribution"
                ),
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "SUI support checkout was not found.",
        )
        return redirect("/")

    product = intent.vending_product

    profile_url = reverse(
        "public_profile_root",
        kwargs={
            "username": product.seller.username,
        },
    )

    metadata = intent.metadata or {}

    recipient_address = str(
        metadata.get(
            "sui_recipient_address",
            "",
        )
    ).strip()

    try:
        minimum_amount_mist = int(
            metadata.get(
                "sui_required_mist",
                "0",
            )
        )
    except (TypeError, ValueError):
        minimum_amount_mist = 0

    if (
        not tx_digest
        or not recipient_address
        or minimum_amount_mist <= 0
    ):
        messages.error(
            request,
            "SUI support payment information is incomplete.",
        )
        return redirect(
            f"{profile_url}#support-me"
        )

    try:
        intent, _ = settle_sui_payment(
            payment_intent_id=intent.pk,
            tx_digest=tx_digest,
            recipient_address=recipient_address,
            minimum_amount_mist=minimum_amount_mist,
        )

        fulfill_payment_intent(
            intent.pk
        )

    except (
        SuiPaymentSettlementError,
        PaymentFulfillmentError,
    ):
        messages.error(
            request,
            "Unable to verify SUI support payment.",
        )
        return redirect(
            f"{profile_url}"
            f"?support_sui_payment_intent={intent.pk}"
            "#support-me"
        )

    messages.success(
        request,
        "Thank you for your support!",
    )

    return redirect(
        f"{profile_url}#support-me"
    )


@login_required
@require_POST
def verify_credit_sui_payment(request):
    from .models import PaymentIntent
    from .payment_services import fulfill_payment_intent
    from .sui_payment_services import (
        SuiPaymentSettlementError,
        settle_sui_payment,
    )

    payment_intent_id = request.POST.get(
        "payment_intent_id"
    )

    tx_digest = str(
        request.POST.get(
            "tx_digest",
            "",
        )
    ).strip()

    try:
        intent = (
            PaymentIntent.objects
            .select_related("credit_package")
            .get(
                pk=payment_intent_id,
                user=request.user,
                purpose="credit_purchase",
                settlement_source=(
                    PaymentIntent.SETTLEMENT_SUI
                ),
            )
        )
    except (
        PaymentIntent.DoesNotExist,
        ValueError,
        TypeError,
    ):
        messages.error(
            request,
            "SUI credit checkout was not found.",
        )

        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    metadata = intent.metadata or {}

    recipient_address = str(
        metadata.get(
            "sui_recipient_address",
            "",
        )
    ).strip()

    try:
        minimum_amount_mist = int(
            metadata.get(
                "sui_required_mist",
                "0",
            )
        )
    except (TypeError, ValueError):
        minimum_amount_mist = 0

    if (
        not recipient_address
        or minimum_amount_mist <= 0
    ):
        messages.error(
            request,
            "SUI payment quote is missing or invalid.",
        )

        return redirect(
            "public_profile_root",
            username="BuyCredits",
        )

    try:
        intent, _ = settle_sui_payment(
            payment_intent_id=intent.pk,
            tx_digest=tx_digest,
            recipient_address=recipient_address,
            minimum_amount_mist=minimum_amount_mist,
        )

        fulfill_payment_intent(
            intent.pk
        )
    except SuiPaymentSettlementError as exc:
        messages.error(
            request,
            str(exc),
        )

        return redirect(
            f"{reverse('public_profile_root', kwargs={'username': 'BuyCredits'})}"
            f"?sui_payment_intent={intent.pk}"
        )

    messages.success(
        request,
        (
            f"Payment verified. "
            f"{intent.credit_package.credits:,} "
            f"FANZ Credits added to your wallet."
        ),
    )

    return redirect(
        "public_profile_root",
        username="BuyCredits",
    )


@login_required
@require_POST
def promote_existing_post(request, post_id):
    """Purchase permanent distribution of an existing post."""
    from django.core.exceptions import ValidationError
    from django.http import HttpResponseBadRequest
    from django.utils.translation import gettext as _
    from .alltags_services import (
        AllTagsPromotionDenied,
        purchase_alltags_promotion,
    )
    from .models import AllTagsPromotion, BidWallet

    if request.POST.get("confirm_alltags") != "yes":
        return HttpResponseBadRequest(
            _("Promotion confirmation is required.")
        )

    post = get_object_or_404(
        FeedPost,
        pk=post_id,
        user=request.user,
        deleted_at__isnull=True,
    )

    destination = reverse(
        "public_profile_root",
        args=[request.user.username],
    )

    try:
        purchase_alltags_promotion(
            creator=request.user,
            post=post,
        )
    except AllTagsPromotionDenied as exc:
        if exc.reason == exc.INSUFFICIENT_CREDITS:
            message = _("Insufficient credits. No charge.")
        elif exc.reason == exc.DAILY_LIMIT:
            message = _(
                "Free post promotion limit reached. No charge."
            )
        else:
            message = _(
                "This post is not eligible for promotion."
            )
        messages.error(request, message)

    except ValidationError:
        if AllTagsPromotion.objects.filter(
            post_id=post.pk,
            creator=request.user,
        ).exists():
            messages.info(
                request,
                _("This post is already promoted.")
            )
        else:
            messages.error(
                request,
                _("Promotion could not be completed. No charge.")
            )

    except (FeedPost.DoesNotExist, BidWallet.DoesNotExist):
        messages.error(
            request,
            _("Promotion could not be completed. No charge.")
        )

    else:
        messages.success(
            request,
            _("Promotion successful! You paid 20 CR.")
        )

    return redirect(f"{destination}#post-{post.pk}")
