"""Presentation-only recognition of published commercial AutoPosts."""

from dataclasses import dataclass

from auctions.ai_services.autopost_links import (
    resolve_campaign_destination,
)
from auctions.ai_services.autopost_public_personality import (
    PERSONALITY_MARKERS,
)


CTA_LABELS = {
    "founder": {
        "en": "Buy Your Name",
        "es": "Compra tu nombre",
        "pt": "Compre seu nome",
    },
    "credits": {
        "en": "Buy FANZ Credits",
        "es": "Compra créditos FANZ",
        "pt": "Compre créditos FANZ",
    },
    "autopost": {
        "en": "AutoPoster",
        "es": "AutoPoster",
        "pt": "AutoPoster",
    },
    "custom": {
        "en": "Learn more",
        "es": "Más información",
        "pt": "Saiba mais",
    },
}


@dataclass(frozen=True)
class PublicAutoPostPresentation:
    caption: str
    suffix: str


def recognize_public_autopost_ending(
    *, post, publication, affiliate_code=None
):
    """Separate only an authentic, unchanged public AutoPost ending."""

    if post.is_paid or not post.is_public or publication is None:
        return None

    if (
        publication.billing_mode != "pay_per_post"
        or publication.status != "published"
        or publication.feed_post_id != post.pk
        or publication.configuration.account_id != post.user_id
        or publication.published_at is None
    ):
        return None

    drafts = publication.translations
    suffixes = publication.suffix_translations

    if not isinstance(drafts, dict) or not isinstance(suffixes, dict):
        return None

    english = drafts.get("en")

    if (
        not isinstance(english, dict)
        or english.get("content") != post.content
    ):
        return None

    displayed = post.display_content
    marker = PERSONALITY_MARKERS.get(publication.personality)

    if not isinstance(displayed, str) or not marker:
        return None

    tags = publication.reserved_hashtags

    if not isinstance(tags, list) or len(tags) != 6:
        return None

    if not all(isinstance(tag, str) for tag in tags):
        return None

    body, separator, hashtag_line = displayed.rpartition("\n\n")

    if (
        not separator
        or hashtag_line != " ".join("#" + tag for tag in tags)
    ):
        return None

    campaign = publication.campaign
    destination = publication.destination_url

    if bool(campaign) != bool(destination):
        return None

    if campaign:
        if campaign not in CTA_LABELS:
            return None

        try:
            approved = resolve_campaign_destination(
                campaign=campaign,
                custom_url=destination if campaign == "custom" else None,
            )
        except (ValueError, TypeError):
            return None

        if approved.url != destination:
            return None

        if any(char in destination for char in "<>\\"):
            return None

    for language in ("en", "es", "pt"):
        draft = drafts.get(language)

        if (
            not isinstance(draft, dict)
            or draft.get("content") != displayed
        ):
            continue

        closer = suffixes.get(language)

        if (
            not isinstance(closer, str)
            or not closer.startswith(marker + " ")
            or "\n" in closer
            or "\r" in closer
        ):
            continue

        ending = "\n" + closer

        if campaign:
            ending += "\n" + destination

        if not body.endswith(ending):
            continue

        caption = body[:-len(ending)].strip()

        if not caption:
            continue

        suffix = "↳ " + closer

        if campaign:
            label = CTA_LABELS[campaign][language]
            from auctions.affiliate_presentation import (
                affiliate_campaign_url,
            )

            link = affiliate_campaign_url(
                campaign, destination, affiliate_code,
            )

            suffix += f"\n\n[{label}](<{link}>)"

        return PublicAutoPostPresentation(
            caption=caption,
            suffix=suffix,
        )

    return None
