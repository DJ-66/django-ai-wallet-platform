"""Presentation tags for independently uploaded premium covers."""

from django import template
from django.utils.translation import get_language

from auctions.premium_covers import (
    premium_cover_eligible,
    premium_cover_presentation,
)

register = template.Library()


@register.simple_tag
def get_premium_cover(post):
    return premium_cover_presentation(
        post,
        get_language(),
    )


@register.simple_tag
def supports_premium_cover(post):
    return premium_cover_eligible(post)


@register.simple_tag
def has_premium_multimedia(post):
    """Protect locked multimedia previews, including mixed galleries."""

    return bool(
        post.is_paid
        and any(
            media.is_active
            and media.media_type in ("audio", "video", "pdf")
            for media in post.media.all()
        )
    )
