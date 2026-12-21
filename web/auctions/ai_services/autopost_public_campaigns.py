"""Public campaign rotation with reserved custom promotion slots."""

from auctions.ai_services.autopost_composer import (
    compose_autopost_suffix,
)
from auctions.ai_services.autopost_suffixes import CAMPAIGN_ORDER


def select_public_campaign(
    *,
    post_number,
    cta_every,
    enabled_campaigns,
):
    if type(post_number) is not int or post_number < 1:
        raise ValueError("Invalid publication sequence.")

    if type(cta_every) is not int or not 1 <= cta_every <= 10:
        raise ValueError("Invalid custom promotion frequency.")

    platform_campaigns = tuple(
        campaign
        for campaign in CAMPAIGN_ORDER
        if campaign != "custom"
        and campaign in enabled_campaigns
    )

    custom_enabled = "custom" in enabled_campaigns

    if custom_enabled and post_number % cta_every == 0:
        return "custom"

    if not platform_campaigns:
        return None

    previous_slots = post_number - 1

    if custom_enabled:
        previous_slots -= previous_slots // cta_every

    return platform_campaigns[
        previous_slots % len(platform_campaigns)
    ]


def compose_public_autopost_suffix(
    *,
    publication_key,
    post_number,
    cta_every,
    personality,
    enabled_campaigns,
    custom_title="",
):
    campaign = select_public_campaign(
        post_number=post_number,
        cta_every=cta_every,
        enabled_campaigns=enabled_campaigns,
    )

    # Reuse the existing approved multilingual copy and
    # deterministic variant selection for one selected campaign.
    return compose_autopost_suffix(
        publication_key=publication_key,
        post_number=post_number,
        cta_every=1,
        personality=personality,
        enabled_campaigns=(campaign,) if campaign else (),
        custom_title=custom_title,
    )
