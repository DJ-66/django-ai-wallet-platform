"""Read-only affiliate presentation and referral navigation."""

import re

from django.conf import settings
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .ai_services.autopost_links import resolve_campaign_destination
from .models import AffiliateWeeklyPayout, BidWallet
from .affiliate_commissions import (
    AffiliateAccountingError,
    affiliate_ledger_totals,
)
from .utils import SYSTEM_WALLET_USERNAME


PLATFORM_CAMPAIGNS = ("founder", "credits", "autopost")


def presentation_enabled():
    return getattr(
        settings, "FANZ_AFFILIATE_PRESENTATION_ENABLED", False
    )


def valid_referral_code(code):
    return (
        isinstance(code, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,12}", code) is not None
    )


def eligible_referral(code):
    if not valid_referral_code(code):
        return False

    return BidWallet.objects.filter(
        referral_code=code,
        user__is_active=True,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).exists()


def affiliate_codes_for_posts(posts):
    """Resolve eligible creator codes in one batch, not per post."""

    if not presentation_enabled():
        return {}

    account_ids = set()

    for post in posts:
        publication = getattr(post, "autopost_publication", None)

        if (
            publication is not None
            and publication.billing_mode == "pay_per_post"
            and publication.status == "published"
            and publication.campaign in PLATFORM_CAMPAIGNS
        ):
            account_ids.add(post.user_id)

    if not account_ids:
        return {}

    rows = BidWallet.objects.filter(
        user_id__in=account_ids,
        user__is_active=True,
    ).exclude(
        user__username=SYSTEM_WALLET_USERNAME,
    ).values_list("user_id", "referral_code")

    return {
        user_id: code
        for user_id, code in rows
        if valid_referral_code(code)
    }


def affiliate_campaign_url(campaign, destination, code):
    if (
        presentation_enabled()
        and campaign in PLATFORM_CAMPAIGNS
        and valid_referral_code(code)
    ):
        return reverse(
            "affiliate_campaign",
            kwargs={
                "campaign": campaign,
                "referral_code": code,
            },
        )

    return destination


@never_cache
@require_GET
def affiliate_campaign_redirect(request, campaign, referral_code):
    """Preserve anonymous referral attribution without changing ownership."""

    if campaign not in PLATFORM_CAMPAIGNS:
        raise Http404("Unknown campaign.")

    destination = resolve_campaign_destination(
        campaign=campaign,
    ).url

    if (
        presentation_enabled()
        and not request.user.is_authenticated
        and eligible_referral(referral_code)
    ):
        existing = request.session.get("referral_code")

        # Retain the first valid campaign referral.
        # Explicit signup QR links keep their existing behavior.
        if not eligible_referral(existing):
            request.session["referral_code"] = referral_code
            request.session.pop("referral_business_slug", None)

    return redirect(destination)


def wallet_affiliate_summary(user):
    if (
        not presentation_enabled()
        or user.username == SYSTEM_WALLET_USERNAME
    ):
        return None

    try:
        totals = affiliate_ledger_totals(user.pk)
        paid = totals["paid"]
        pending = totals["pending"]
        review_required = False
    except AffiliateAccountingError:
        paid = AffiliateWeeklyPayout.objects.filter(
            affiliate_id_snapshot=user.pk,
        ).aggregate(total=Sum("amount_credits"))["total"] or 0

        pending = None
        review_required = True

    referrals = BidWallet.objects.filter(
        referred_by_id=user.pk,
        user__is_active=True,
    ).exclude(user_id=user.pk).count()

    return {
        "referrals": referrals,
        "paid": paid,
        "pending": pending,
        "review_required": review_required,
    }
