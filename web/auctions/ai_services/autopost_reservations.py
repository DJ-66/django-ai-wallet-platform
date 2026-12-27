"""Atomic, idempotent AutoPost reservations. No publishing occurs here."""

from datetime import timedelta
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from auctions.ai_services.autopost_composer import (
    compose_autopost_suffix,
)
from auctions.ai_services.autopost_links import (
    resolve_campaign_destination,
)
from auctions.models import (
    AutoPostConfiguration,
    AutoPostPublication,
    PlatformMediaAsset,
)


@transaction.atomic
def reserve_autopost(*, account_id, request_key, scheduled_for):
    if not isinstance(request_key, str) or not request_key.strip():
        raise ValidationError("Reservation request key is required.")

    request_key = request_key.strip()
    publication_key = "autopost:" + sha256(
        f"{account_id}:{request_key}".encode("utf-8")
    ).hexdigest()

    if timezone.is_naive(scheduled_for):
        raise ValidationError("Scheduled time must be timezone-aware.")

    config = (
        AutoPostConfiguration.objects
        .select_for_update()
        .get(account_id=account_id)
    )

    existing = AutoPostPublication.objects.filter(
        publication_key=publication_key,
        configuration=config,
    ).first()

    if existing is not None:
        return existing

    if not config.enabled:
        raise ValidationError("AutoPost is disabled for this account.")

    from auctions.ai_services.autopost_entitlements import (
        has_active_autopost_entitlement,
    )

    config.full_clean()

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from auctions.ai_services.autopost_public_payments import (
            validate_public_authorization,
        )

        validate_public_authorization(config)

        if scheduled_for < timezone.now():
            raise ValidationError(
                "Public AutoPost must be scheduled in the future."
            )

        from auctions.ai_services.autopost_public_policy import (
            public_pending_filter,
        )

        if AutoPostPublication.objects.filter(
            public_pending_filter(),
            configuration=config,
        ).exists():
            raise ValidationError(
                "Account already has a pending AutoPost publication."
            )

        last_published = (
            AutoPostPublication.objects.filter(
                configuration=config,
                status=AutoPostPublication.STATUS_PUBLISHED,
                published_at__isnull=False,
            )
            .order_by("-published_at")
            .values_list("published_at", flat=True)
            .first()
        )

        if (
            last_published is not None
            and scheduled_for < last_published + timedelta(hours=24)
        ):
            raise ValidationError(
                "AutoPost requires 24 hours between successful releases."
            )

    else:
        if not has_active_autopost_entitlement(account_id=account_id):
            raise ValidationError(
                "Active AutoPost entitlement required."
            )

        if scheduled_for < timezone.now() + timedelta(hours=24):
            raise ValidationError(
                "AutoPost requires at least 24 hours of scheduling lead time."
            )

    interval = timedelta(hours=config.interval_hours)

    slots = AutoPostPublication.objects.filter(configuration=config)

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from auctions.ai_services.autopost_public_policy import (
            public_terminal_failure_filter,
        )

        slots = slots.exclude(public_terminal_failure_filter())

    earlier = (
        slots.filter(scheduled_for__lte=scheduled_for)
        .order_by("-scheduled_for", "-pk")
        .first()
    )

    later = (
        slots.filter(scheduled_for__gt=scheduled_for)
        .order_by("scheduled_for", "pk")
        .first()
    )

    if (
        (earlier and scheduled_for - earlier.scheduled_for < interval)
        or (later and later.scheduled_for - scheduled_for < interval)
    ):
        raise ValidationError(
            "AutoPost schedule violates the account posting interval."
        )

    assets = list(
        PlatformMediaAsset.objects
        .select_for_update()
        .filter(
            account_id=account_id,
            is_active=True,
        )
        .order_by("display_order", "pk")
    )

    if not assets:
        raise ValidationError("No active AutoPost images available.")

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from django.db.models import Count
        from auctions.ai_services.autopost_media_rotation import (
            choose_public_media_id,
        )

        available = {
            asset.pk: asset
            for asset in assets
            if asset.image.storage.exists(asset.image.name)
        }

        if not available:
            raise ValidationError(
                "No accessible AutoPost images available."
            )

        published = AutoPostPublication.objects.filter(
            configuration=config,
            status=AutoPostPublication.STATUS_PUBLISHED,
        )

        counts = {
            row["media_asset_id"]: row["total"]
            for row in published.values("media_asset_id").annotate(
                total=Count("id")
            )
        }

        previous_id = (
            published.order_by("-updated_at", "-pk")
            .values_list("media_asset_id", flat=True)
            .first()
        )

        selected_id = choose_public_media_id(
            eligible_ids=available,
            publication_counts=counts,
            previous_id=previous_id,
            publication_key=publication_key,
        )

        asset = available[selected_id]

    else:
        index = config.next_media_index % len(assets)
        asset = assets[index]

    if not asset.image.storage.exists(asset.image.name):
        raise ValidationError("Selected AutoPost image is missing.")

    import hashlib
    import random
    import re

    tags = config.approved_hashtags
    if (
        not isinstance(tags, list)
        or not 6 <= len(tags) <= 12
        or any(
            not isinstance(tag, str)
            or re.fullmatch(r"[A-Za-z0-9_]+", tag) is None
            for tag in tags
        )
        or len({tag.lower() for tag in tags}) != len(tags)
    ):
        raise ValidationError(
            "Provide 6 to 12 unique approved hashtags for reservation."
        )

    if len(tags) > 6:
        seed = hashlib.sha256(
            publication_key.encode("utf-8")
        ).digest()
        tags = random.Random(seed).sample(tags, 6)

    from auctions.hashtag_intelligence import with_creator_hashtag

    tags = with_creator_hashtag(tags, config.account)

    sequence = config.next_sequence
    personality = config.personality

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from auctions.ai_services.autopost_public_personality import (
            select_public_personality,
        )

        personality = select_public_personality(
            account_id=account_id,
            sequence=sequence,
            configured=personality,
        )

    composer = compose_autopost_suffix

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from auctions.ai_services.autopost_public_campaigns import (
            compose_public_autopost_suffix,
        )

        composer = compose_public_autopost_suffix

    suffix = composer(
        publication_key=publication_key,
        post_number=sequence,
        cta_every=config.cta_every,
        personality=personality,
        enabled_campaigns=tuple(config.enabled_campaigns),
        custom_title=config.custom_cta_title,
    )

    destination_url = ""
    if suffix.kind == "cta":
        if suffix.campaign == "custom":
            destination = resolve_campaign_destination(
                campaign="custom",
                custom_url=config.custom_cta_url,
            )
        else:
            destination = resolve_campaign_destination(
                campaign=suffix.campaign,
            )
        destination_url = destination.url

    suffix_translations = dict(suffix.translations)

    if config.billing_mode == config.BILLING_PAY_PER_POST:
        from auctions.ai_services.autopost_public_personality import (
            mark_public_personality,
        )

        suffix_translations = mark_public_personality(
            personality=suffix.personality,
            translations=suffix_translations,
        )

    reservation = AutoPostPublication.objects.create(
        configuration=config,
        publication_key=publication_key,
        sequence_number=sequence,
        billing_mode=config.billing_mode,
        media_asset=asset,
        scheduled_for=scheduled_for,
        personality=suffix.personality,
        campaign=suffix.campaign or "",
        variant_index=suffix.variant_index,
        destination_url=destination_url,
        suffix_translations=suffix_translations,
        reserved_hashtags=list(tags),
    )

    config.next_sequence = sequence + 1
    config.next_media_index += 1
    config.save(update_fields=[
        "next_sequence",
        "next_media_index",
    ])

    return reservation
