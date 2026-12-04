"""Extend hashtag browsing without changing commercial discovery rules."""

from auctions.models import FeedPost
from auctions.services import get_public_hashtag_posts
from auctions.templatetags.youtube_media import extract_youtube_media


def get_hashtag_browsing_posts(hashtag):
    existing = get_public_hashtag_posts(hashtag)

    candidates = (
        FeedPost.objects
        .filter(
            hashtags=hashtag,
            is_public=True,
            is_paid=False,
            content__icontains="youtu",
        )
        .values_list("pk", "content")
        .distinct()
    )

    youtube_ids = [
        post_id
        for post_id, content in candidates
        if extract_youtube_media(content)
    ]

    from django.db.models import Q

    return (
        FeedPost.objects
        .filter(
            is_public=True,
            is_paid=False,
        )
        .filter(
            Q(pk__in=existing.values("pk"))
            | Q(pk__in=youtube_ids)
        )
        .select_related(
            "user",
            "user__profile",
            "user__bidwallet",
        )
        .prefetch_related(
            "media",
            "hashtags",
            "likes",
        )
        .order_by("-created_at", "-pk")
    )
