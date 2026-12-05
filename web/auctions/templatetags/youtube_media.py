"""Render YouTube media independently of ordinary post HTML."""

from html.parser import HTMLParser

from django import template
from django.utils.translation import get_language

from auctions.templatetags.post_content import (
    post_main_caption,
    render_post_content,
)
from auctions.youtube_embeds import parse_youtube_url
from auctions.validators import is_valid_founder_handle

register = template.Library()


class YouTubeLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href", "")
            media = parse_youtube_url(href)
            if media:
                self.links.append(media)


def extract_youtube_media(content):
    parser = YouTubeLinks()

    parser.feed(str(render_post_content(content)))
    parser.close()

    results = []
    seen = set()

    for media in parser.links:
        key = (media["kind"], media["id"])

        if key not in seen:
            seen.add(key)
            results.append(media)

        if len(results) == 3:
            break

    return results


LABELS = {
    "en": {
        "video": "Load YouTube video",
        "playlist": "Load YouTube playlist",
        "open": "Open on YouTube",
    },
    "es": {
        "video": "Cargar video de YouTube",
        "playlist": "Cargar lista de YouTube",
        "open": "Abrir en YouTube",
    },
    "pt": {
        "video": "Carregar vídeo do YouTube",
        "playlist": "Carregar playlist do YouTube",
        "open": "Abrir no YouTube",
    },
}


@register.inclusion_tag(
    "auctions/includes/_post_youtube.html",
    takes_context=True,
)
def post_youtube_media(context, post):
    # First release deliberately excludes paid,
    # private and deleted posts.
    if (
        not getattr(post, "is_public", False)
        or getattr(post, "is_paid", True)
        or getattr(post, "deleted_at", None)
    ):
        return {"youtube_media": []}

    # Multimedia privileges belong to the actual post
    # author, not the viewer or the account's operator.
    # Paid subdomain capabilities are not implemented.
    author = getattr(post, "user", None)
    username = getattr(author, "username", "")

    if (
        not isinstance(username, str)
        or not 1 <= len(username) <= 4
        or not is_valid_founder_handle(username)
    ):
        return {"youtube_media": []}

    language = str(
        context.get("language") or get_language() or "en"
    ).lower().split("-")[0]

    labels = LABELS.get(language, LABELS["en"])

    # Use the original post as the authoritative
    # source of external media identifiers.
    original = extract_youtube_media(post.content)

    # Only promote links present in the displayed
    # main caption, excluding marketing suffixes.
    displayed = {
        (item["kind"], item["id"])
        for item in extract_youtube_media(
            post_main_caption(post)
        )
    }

    results = []

    for media in original:
        if (media["kind"], media["id"]) in displayed:
            results.append({
                **media,
                "label": labels[media["kind"]],
                "open_label": labels["open"],
            })

    return {"youtube_media": results}


@register.filter
def youtube_post_caption(post):
    """Remove redundant standalone URLs without changing stored content."""

    caption = post_main_caption(post)

    result = post_youtube_media({}, post)

    if not result["youtube_media"]:
        return render_post_content(caption)

    represented = {
        item["embed_url"]
        for item in result["youtube_media"]
    }

    lines = []

    for line in str(caption).splitlines():
        media = parse_youtube_url(line.strip())

        if media and media["embed_url"] in represented:
            continue

        lines.append(line)

    return render_post_content(
        "\n".join(lines).strip()
    )
