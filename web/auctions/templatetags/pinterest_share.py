"""User-initiated Pinterest sharing of eligible public post artwork."""

from urllib.parse import urlencode, urlsplit

from django import template
from django.urls import reverse
from django.utils.html import strip_tags

register = template.Library()


def eligible_image_url(post):
    """Return an eligible image URL, or None."""

    if (
        not post.pk
        or not post.is_public
        or post.is_paid
        or post.deleted_at is not None
    ):
        return None

    media_items = list(post.media.all())

    active = [
        media for media in media_items
        if media.is_active
    ]

    # Pinterest V1 shares image posts only.
    if any(media.media_type != "image" for media in active):
        return None

    if len(active) > 3:
        return None

    if active:
        for media in active:
            if media.file:
                return media.file.url

        return None

    # Match existing legacy image fallback behavior.
    if not media_items and post.image:
        return post.image.url

    return None


def eligible_youtube_thumbnail(context, post):
    """Return artwork for an eligible, publicly embedded YouTube video."""
    import re

    from auctions.templatetags.youtube_media import post_youtube_media

    if (
        not post.pk
        or not post.is_public
        or post.is_paid
        or post.deleted_at is not None
    ):
        return None

    media = post_youtube_media(context, post)["youtube_media"]

    for item in media:
        if item["kind"] == "video":
            video_id = item["id"]

        elif item["kind"] == "playlist":
            # The validated canonical watch URL may
            # identify a video within a playlist.
            # Never use the playlist ID as a video ID.
            from urllib.parse import parse_qs
            from auctions.youtube_embeds import parse_youtube_url

            canonical = parse_youtube_url(item["url"])

            if not canonical:
                continue

            parsed = urlsplit(canonical["url"])

            if (
                parsed.scheme != "https"
                or parsed.netloc != "www.youtube.com"
                or parsed.path != "/watch"
            ):
                continue

            values = parse_qs(parsed.query).get("v", [])

            if len(values) != 1:
                continue

            video_id = values[0]

        else:
            continue

        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return (
                "https://i.ytimg.com/vi/"
                + video_id
                + "/hqdefault.jpg"
            )

    return None


def _free_pinterest_share_url(context, post):
    image = eligible_image_url(post)

    if not image:
        thumbnail = eligible_youtube_thumbnail(context, post)

        if not thumbnail or context.get("request") is None:
            return ""

        origin = "https://fanz.to"

        destination = origin + reverse(
            "post_detail",
            args=[post.pk],
        )

        description = strip_tags(
            getattr(post, "display_title", "")
            or post.title
            or "Discover FANZ"
        ).strip()[:120]

        description += f" | Fanz.to/{post.user.username}"

        return (
            "https://www.pinterest.com/pin/create/button/?"
            + urlencode({
                "url": destination,
                "media": thumbnail,
                "description": description,
            })
        )

    request = context.get("request")

    if request is None:
        return ""

    # Use the canonical public FANZ destination.
    origin = "https://fanz.to"

    destination = origin + reverse(
        "post_detail",
        args=[post.pk],
    )

    # Accept only locally hosted public media.
    parsed = urlsplit(image)

    if (
        parsed.scheme
        or parsed.netloc
        or not parsed.path.startswith("/media/")
        or image.startswith("//")
        or "\\" in image
    ):
        return ""

    image_url = origin + image

    description = strip_tags(
        post.title or "Discover FANZ"
    ).strip()[:120]

    return (
        "https://www.pinterest.com/pin/create/button/?"
        + urlencode({
            "url": destination,
            "media": image_url,
            "description": description,
        })
    )


@register.simple_tag(takes_context=True)
def pinterest_share_url(context, post):
    """Share public promotional artwork, never purchased media."""
    from urllib.parse import urlencode, urlsplit

    from django.urls import reverse
    from django.utils.translation import get_language

    from auctions.premium_covers import (
        premium_cover_presentation,
    )

    if not post.is_paid:
        return _free_pinterest_share_url(context, post)

    if not post.is_public or post.deleted_at is not None:
        return ""

    request = context.get("request")

    if request is None:
        return ""

    presentation = premium_cover_presentation(
        post,
        get_language(),
    )

    if not presentation:
        return ""

    artwork = presentation.get("artwork_url")

    if not artwork:
        return ""

    origin = "https://fanz.to"
    parsed = urlsplit(artwork)

    if (
        not post.pk
        or parsed.scheme
        or parsed.netloc
        or not parsed.path.startswith("/media/feed/premium_covers/")
        or artwork.startswith("//")
        or chr(92) in artwork
        or parsed.query
        or parsed.fragment
    ):
        return ""

    from urllib.parse import unquote

    decoded_path = unquote(parsed.path)

    if (
        ".." in decoded_path.split("/")
        or chr(92) in decoded_path
        or not decoded_path.startswith(
            "/media/feed/premium_covers/"
        )
    ):
        return ""

    media_url = origin + artwork

    destination = origin + reverse(
        "post_detail",
        args=[post.pk],
    )

    title = (
        getattr(post, "display_title", "")
        or post.title
        or presentation["brand"]
    )

    description = strip_tags(
        str(title)
    ).strip()[:120]

    description += (
        f" | Fanz.to/{presentation['username']}"
    )

    return (
        "https://www.pinterest.com/pin/create/button/?"
        + urlencode({
            "url": destination,
            "media": media_url,
            "description": description,
        })
    )
