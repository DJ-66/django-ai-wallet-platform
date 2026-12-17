"""Bound Community Feed preparation to one mixed-content page."""
from datetime import datetime
from itertools import islice

from django.core import signing
from django.db.models import Q

from .services import prepare_feed_posts
from .templatetags.youtube_media import extract_youtube_media

PAGE_SIZE = 10
_CURSOR_SALT = "fanz.community-feed.v1"
_KIND_RANK = {"post": 2, "business_update": 1, "event": 0}


def _decode_cursor(token):
    if not token or len(token) > 512:
        return None
    try:
        pinned, created, kind, pk = signing.loads(
            token, salt=_CURSOR_SALT, max_age=86400,
        )
        if pinned not in (0, 1) or kind not in (0, 1, 2):
            return None
        if type(pk) is not int or pk < 1 or (pinned and kind != 2):
            return None
        return pinned, datetime.fromisoformat(created), kind, pk
    except (signing.BadSignature, ValueError, TypeError, OverflowError):
        return None


def _encode_cursor(key):
    pinned, created, kind, pk = key
    return signing.dumps(
        [pinned, created.isoformat(), kind, pk], salt=_CURSOR_SALT,
    )


def _after(queryset, kind, cursor):
    """Apply the shared descending (pin, creation time, kind, id) ordering."""
    if cursor is None:
        return queryset
    pinned, created, cursor_kind, pk = cursor
    rank = _KIND_RANK[kind]
    older = Q(created_at__lt=created)
    if rank < cursor_kind:
        older |= Q(created_at=created)
    elif rank == cursor_kind:
        older |= Q(created_at=created, pk__lt=pk)

    if kind == "post":
        return queryset.filter(
            Q(community_pin_rank__lt=pinned)
            | (Q(community_pin_rank=pinned) & older)
        )
    # Non-post items never have a pin rank.
    return queryset if pinned else queryset.filter(older)


def _post_keys(queryset):
    # Keep the exact canonical-content YouTube exclusion. Only scan lightweight
    # rows until we find enough eligible posts; don't hydrate their relations.
    rows = queryset.order_by(
        "-community_pin_rank", "-created_at", "-pk",
    ).values_list("pk", "created_at", "community_pin_rank", "content").iterator(
        chunk_size=32,
    )
    try:
        eligible = (
            ((pinned, created, _KIND_RANK["post"], pk), "post", pk)
            for pk, created, pinned, content in rows
            if not extract_youtube_media(content)
        )
        return list(islice(eligible, PAGE_SIZE + 1))
    finally:
        rows.close()


def _other_keys(queryset, kind):
    return [
        ((0, created, _KIND_RANK[kind], pk), kind, pk)
        for pk, created in queryset.order_by(
            "-created_at", "-pk",
        ).values_list("pk", "created_at")[:PAGE_SIZE + 1]
    ]


def build_community_page(posts, business_updates, events, *, language, cursor=None):
    """Select at most ten visible items before preparing their display fields."""
    after = _decode_cursor(cursor)
    streams = {
        "post": posts,
        "business_update": business_updates,
        "event": events,
    }
    candidates = _post_keys(_after(posts, "post", after))
    for kind in ("business_update", "event"):
        candidates.extend(_other_keys(_after(streams[kind], kind, after), kind))
    selected = sorted(candidates, key=lambda item: item[0], reverse=True)[:PAGE_SIZE]
    ids = {kind: [] for kind in streams}
    for _, kind, pk in selected:
        ids[kind].append(pk)

    objects = {}
    for kind, queryset in streams.items():
        if not ids[kind]:
            continue
        # Reapply the original visibility filters on hydration.
        rows = queryset.filter(pk__in=ids[kind])
        if kind == "post":
            rows = prepare_feed_posts(rows, language=language)
        for obj in rows:
            if kind == "post" and extract_youtube_media(obj.content):
                continue
            objects[kind, obj.pk] = obj

    feed_items = [
        {"item_type": kind, "created_at": key[1], "object": objects[kind, pk]}
        for key, kind, pk in selected
        if (kind, pk) in objects
    ]
    next_cursor = (
        _encode_cursor(selected[-1][0])
        if len(candidates) > PAGE_SIZE else None
    )
    return feed_items, next_cursor, after is not None
