"""Select an eligible founder's existing pinned YouTube post."""

from auctions.models import FounderAccount
from auctions.templatetags.youtube_media import post_youtube_media


def select_founder_youtube_post(*, profile_user, posts, language):
    username = profile_user.username

    if not 1 <= len(username) <= 4:
        return None

    eligible = FounderAccount.objects.filter(
        current_account=profile_user,
        handle__iexact=username,
        owner_root__isnull=False,
        status__in=(
            FounderAccount.STATUS_OWNED,
            FounderAccount.STATUS_LISTED,
        ),
    ).exists()

    if not eligible:
        return None

    candidates = sorted(
        (
            post for post in posts
            if post.user_id == profile_user.pk
            and post.is_pinned
            and post.is_public
            and not post.is_paid
            and not post.deleted_at
        ),
        key=lambda post: (post.created_at, post.pk),
        reverse=True,
    )

    for post in candidates:
        media = post_youtube_media(
            {"language": language},
            post,
        )

        if media["youtube_media"]:
            return post

    return None
