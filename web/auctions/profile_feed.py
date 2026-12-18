"""Bound profile feed preparation while preserving profile-wide statistics."""
from django.core.paginator import Paginator

from .founder_youtube_showcase import select_founder_youtube_post
from .models import PostLike
from .services import prepare_feed_posts


PROFILE_FEED_PAGE_SIZE = 10


def build_profile_feed(queryset, *, profile_user, language, page_number,
                       show_profile_credits, paginate=True):
    queryset = queryset.order_by("-is_pinned", "-created_at", "-pk")
    post_count = queryset.count()
    premium_count = queryset.filter(is_paid=True).count()
    likes_count = PostLike.objects.filter(post__in=queryset).count()

    if paginate:
        page = Paginator(queryset, PROFILE_FEED_PAGE_SIZE).get_page(page_number)
        posts = prepare_feed_posts(page.object_list, language=language)
    else:
        page = None
        posts = prepare_feed_posts(queryset, language=language)

    # The founder showcase remains visible independently of the archive page.
    showcase = None
    if show_profile_credits:
        pinned = prepare_feed_posts(
            queryset.filter(is_pinned=True), language=language,
        )
        showcase = select_founder_youtube_post(
            profile_user=profile_user, posts=pinned, language=language,
        )

    return posts, page, post_count, premium_count, likes_count, showcase
