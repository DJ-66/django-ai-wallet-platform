"""Explicit customer authorization for public AutoPoster."""

import os

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from auctions.models import (
    AutoPostConfiguration,
    BidWallet,
    PlatformMediaAsset,
    ScheduledPublication,
)
from auctions.utils import SYSTEM_WALLET_USERNAME
from auctions.ai_services.autopost_public_policy import (
    legacy_creator_accounts,
)
from auctions.ai_services.autopost_entitlements import (
    has_active_autopost_entitlement,
)
from auctions.ai_services.autopost_publication_billing import (
    approved_pilot_ids,
    billing_enabled,
)


ENROLLMENT_FLAG = "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED"


def public_enrollment_enabled():
    return os.environ.get(
        ENROLLMENT_FLAG, "false"
    ).strip().lower() in ("1", "true", "yes", "on")


def check_customer_eligibility(account):
    if not account.is_active:
        raise ValidationError("Activate your FANZ account first.")

    if account.username.casefold() == SYSTEM_WALLET_USERNAME.casefold():
        raise ValidationError("Treasury accounts cannot enroll.")

    if account.username.casefold() in legacy_creator_accounts():
        raise ValidationError("Existing legacy creator account.")

    if (
        billing_enabled()
        or os.environ.get("FANZ_AUTOPOST_PUBLICATION_PILOT_IDS")
    ):
        if account.pk in approved_pilot_ids():
            raise ValidationError("Existing legacy billing account.")

    if has_active_autopost_entitlement(account_id=account.pk):
        raise ValidationError("Existing AutoPost entitlement.")

    if ScheduledPublication.objects.filter(
        creator=account,
        publication_key__startswith="ai:",
    ).exclude(
        status__in=[
            ScheduledPublication.STATUS_PUBLISHED,
            ScheduledPublication.STATUS_FAILED,
        ],
    ).exists():
        raise ValidationError("Existing legacy publication queue.")

    if not BidWallet.objects.filter(user=account).exists():
        raise ValidationError("FANZ wallet unavailable.")


@transaction.atomic
def enroll_public_autopost(
    *,
    account_id,
    confirmed,
    approved_hashtags,
    personality="friendly",
    cta_every=3,
    enabled_campaigns=None,
    custom_cta_title="",
    custom_cta_url="",
):
    if not public_enrollment_enabled():
        raise ValidationError("Public AutoPoster enrollment is disabled.")

    if confirmed is not True:
        raise ValidationError("Explicit billing authorization is required.")

    account = (
        get_user_model().objects.select_for_update()
        .get(pk=account_id)
    )

    check_customer_eligibility(account)

    config = (
        AutoPostConfiguration.objects
        .select_for_update()
        .filter(account=account)
        .first()
    )

    if config is None:
        config = AutoPostConfiguration(
            account=account,
            billing_mode=AutoPostConfiguration.BILLING_PAY_PER_POST,
            interval_hours=24,
        )
    elif (
        config.billing_mode
        != AutoPostConfiguration.BILLING_PAY_PER_POST
    ):
        raise ValidationError("Existing legacy configuration.")

    if (
        not isinstance(approved_hashtags, list)
        or len(approved_hashtags) != 6
        or any(
            not isinstance(tag, str)
            or len(tag) > 50
            for tag in approved_hashtags
        )
    ):
        raise ValidationError("Provide exactly 6 approved hashtags.")

    if not config.enabled or config.pay_per_post_authorized_at is None:
        has_media = (
            PlatformMediaAsset.objects
            .select_for_update()
            .filter(account=account, is_active=True)
            .exclude(image="")
            .exists()
        )

        if not has_media:
            raise ValidationError(
                "Upload and activate at least one image before enabling AutoPoster.",
                code="public_media_required",
            )

    now = timezone.now()

    config.interval_hours = 24
    config.personality = personality
    config.approved_hashtags = approved_hashtags
    config.cta_every = cta_every
    config.enabled_campaigns = (
        [] if enabled_campaigns is None
        else enabled_campaigns
    )
    config.custom_cta_title = custom_cta_title
    config.custom_cta_url = custom_cta_url

    if not config.enabled or config.pay_per_post_authorized_at is None:
        config.pay_per_post_authorized_at = now

    config.enabled = True
    config.public_next_check_at = now
    config.public_last_error = ""

    config.full_clean()
    config.save()

    return config


@transaction.atomic
def pause_public_autopost(*, account_id):
    config = (
        AutoPostConfiguration.objects
        .select_for_update()
        .filter(
            account_id=account_id,
            billing_mode=AutoPostConfiguration.BILLING_PAY_PER_POST,
        )
        .first()
    )

    if config is None:
        return False

    config.enabled = False
    config.pay_per_post_authorized_at = None
    config.public_next_check_at = None
    config.public_last_error = ""

    config.save(update_fields=[
        "enabled",
        "pay_per_post_authorized_at",
        "public_next_check_at",
        "public_last_error",
    ])

    return True
