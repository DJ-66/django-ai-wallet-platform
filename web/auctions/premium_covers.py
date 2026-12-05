"""Independent marketing covers for premium native media."""

SUPPORTED_COVER_MEDIA = frozenset({
    "image",
    "audio",
    "video",
    "pdf",
})

COVER_LANGUAGES = ("en", "es", "pt")


def premium_cover_eligible(post):
    """Never infer cover eligibility from a purchased file URL."""

    if not post.is_paid or post.deleted_at:
        return False

    active_types = {
        item.media_type
        for item in post.media.all()
        if item.is_active
    }

    if active_types:
        return active_types <= SUPPORTED_COVER_MEDIA

    # Preserve eligibility for legacy single-image posts.
    return bool(post.image) and not post.media.exists()


def premium_cover_text(cover, language):
    """Resolve localized cover text independently of post captions."""

    language = str(language or "en").lower().split("-")[0]

    if language not in COVER_LANGUAGES:
        language = "en"

    if not cover.show_text:
        return {"title": "", "subtitle": ""}

    return {
        "title": (
            getattr(cover, f"title_{language}")
            or cover.title_en
        ),
        "subtitle": (
            getattr(cover, f"subtitle_{language}")
            or cover.subtitle_en
        ),
    }


def premium_cover_presentation(post, language):
    """Resolve marketing artwork without exposing purchased media URLs."""

    if not premium_cover_eligible(post):
        return None

    cover = getattr(post, "premium_cover", None)

    if cover is None or not cover.artwork:
        return None

    text = premium_cover_text(cover, language)

    return {
        "artwork_url": cover.artwork.url,
        "heading": premium_cover_heading(
            post,
            text["title"],
            language,
        ),
        "brand": premium_cover_brand(post),
        "username": post.user.username,
        "title": text["title"],
        "subtitle": text["subtitle"],
        "show_text": bool(
            cover.show_text
            and (text["title"] or text["subtitle"])
        ),
        "text_position": cover.text_position,
        "title_size": cover.title_size / 10,
        "artwork_zoom": cover.artwork_zoom / 100,
        "artwork_position_x": cover.artwork_position_x,
        "artwork_position_y": cover.artwork_position_y,
    }


def premium_cover_brand(post):
    """Commercial identity is distinct from the account address."""

    profile = getattr(post.user, "profile", None)

    display_name = (
        getattr(profile, "display_name", "") or ""
    ).strip()

    return display_name or post.user.username


def premium_cover_heading(post, title, language):
    """Keep the creator's identity unchanged across languages."""

    brand = premium_cover_brand(post)

    if not title:
        return brand

    language = str(language or "en").lower().split("-")[0]

    if language in ("es", "pt"):
        return f"{title} de {brand}"

    return f"{brand}'s {title}"
