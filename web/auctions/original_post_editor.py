"""Transactional original-content editing for eligible FANZ posts."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from auctions.hashtags import sync_post_hashtags
from auctions.localization_fingerprint import localization_fingerprint
from auctions.models import FeedPost, FeedPostTranslation, PostUnlock
from auctions.original_post_forms import OriginalPostEditForm
from auctions.original_post_media import (
    MediaSynchronizationError,
    media_lines,
    synchronize_media_line,
)
from auctions.templatetags.post_content import render_post_content
from auctions.templatetags.youtube_media import YouTubeLinks
from auctions.validators import is_valid_founder_handle


def editor_fingerprint(post, *, translations=None):
    """Track editor state without altering localization audit semantics."""
    import hashlib
    import json

    rows = list(
        FeedPostTranslation.objects.filter(post_id=post.pk)
        if translations is None else translations
    )

    payload = {
        "text": localization_fingerprint(post, translations=rows),
        "images": [
            [
                row.language,
                row.image.name or "",
                row.updated_at.isoformat() if row.updated_at else "",
            ]
            for row in sorted(rows, key=lambda item: item.language)
        ],
    }

    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


def single_editable_media(content):
    """Require one unambiguous standalone rendered YouTube link."""
    matches = media_lines(content)

    if len(matches) != 1:
        raise MediaSynchronizationError(
            "Expected exactly one standalone YouTube URL."
        )

    parser = YouTubeLinks()
    parser.feed(str(render_post_content(content)))
    parser.close()

    if len(parser.links) != 1:
        raise MediaSynchronizationError(
            "Rendered YouTube links require manual review."
        )

    media = matches[0][1]

    if parser.links[0]["embed_url"] != media["embed_url"]:
        raise MediaSynchronizationError(
            "Stored and rendered media references differ."
        )

    return media


def original_post_edit_eligible(post):
    """Conservative initial eligibility for original-content editing."""
    if (
        not post.is_public
        or post.is_paid
        or post.deleted_at is not None
    ):
        return False

    username = post.user.username

    if not (
        1 <= len(username) <= 4
        and is_valid_founder_handle(username)
    ):
        return False

    if hasattr(post, "alltags_promotion"):
        return False

    if hasattr(post, "scheduled_publication"):
        return False

    if hasattr(post, "autopost_publication"):
        return False

    if hasattr(post, "creator_edge_publication_receipt"):
        return False


    if PostUnlock.objects.filter(post=post).exists():
        return False

    try:
        single_editable_media(post.content)
    except MediaSynchronizationError:
        return False

    return True


@transaction.atomic
def save_original_post(
    *,
    user,
    post_id,
    data,
    expected_fingerprint,
):
    """Validate and save canonical text and matching translations."""

    post = get_object_or_404(
        FeedPost.objects.select_for_update(),
        pk=post_id,
        user=user,
    )

    if not original_post_edit_eligible(post):
        raise ValidationError(
            _("This post is not eligible for original editing.")
        )

    rows = list(
        FeedPostTranslation.objects
        .select_for_update()
        .filter(post=post)
        .order_by("pk")
    )

    current_fingerprint = editor_fingerprint(
        post,
        translations=rows,
    )

    if expected_fingerprint != current_fingerprint:
        raise ValidationError(
            _("This post has changed. Reload before editing again.")
        )

    old_title = post.title
    old_content = post.content
    old_media = single_editable_media(old_content)

    form = OriginalPostEditForm(data, instance=post)

    if not form.is_valid():
        return form, False

    new_title = form.cleaned_data["title"]
    new_content = form.cleaned_data["content"]

    changes = []

    try:
        new_media = single_editable_media(new_content)

        if old_media["embed_url"] != new_media["embed_url"]:
            for row in rows:

                # Empty localized captions fall back to original text.
                if not row.content.strip():
                    continue

                single_editable_media(row.content)

                updated = synchronize_media_line(
                    row.content,
                    old_media=old_media,
                    new_media=new_media,
                )

                verified = single_editable_media(updated)

                if verified["embed_url"] != new_media["embed_url"]:
                    raise MediaSynchronizationError(
                        "Localized media verification failed."
                    )

                FeedPostTranslation._meta.get_field(
                    "content"
                ).clean(updated, row)

                if updated != row.content:
                    changes.append((row, updated))

    except (MediaSynchronizationError, ValidationError):
        form.add_error(
            "content",
            _(
                "YouTube media references require manual review. "
                "No changes were saved."
            ),
        )
        return form, False

    if new_title != old_title or new_content != old_content:
        post.title = new_title
        post.content = new_content

        post.save(
            update_fields=["title", "content"]
        )

        for row, updated in changes:
            row.content = updated
            row.save(
                update_fields=["content", "updated_at"]
            )

        sync_post_hashtags(post)

    return form, True
