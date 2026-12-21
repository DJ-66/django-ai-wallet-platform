"""Shared safety rules for public AutoPost enrollment and scheduling."""

import json
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q

from auctions.models import AutoPostPublication


def legacy_creator_accounts():
    path = (
        Path(settings.BASE_DIR)
        / "auctions"
        / "data"
        / "ai_creator_media_manifest.json"
    )

    try:
        creators = json.loads(path.read_text())["creators"]

        if not isinstance(creators, list):
            raise ValueError("Invalid creator list.")

        return frozenset(
            creator["account"].casefold()
            for creator in creators
        )

    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValidationError(
            "Legacy creator identities could not be verified."
        ) from exc


def public_pending_filter():
    """A terminal failed reservation does not block future publications."""

    return (
        Q(status__in=[
            AutoPostPublication.STATUS_RESERVED,
            AutoPostPublication.STATUS_PROCESSING,
            AutoPostPublication.STATUS_READY,
        ])
        | Q(
            status=AutoPostPublication.STATUS_FAILED,
            next_retry_at__isnull=False,
        )
    )


def public_terminal_failure_filter():
    return Q(
        status=AutoPostPublication.STATUS_FAILED,
        next_retry_at__isnull=True,
    )


def validate_public_hashtag_limit(translations):
    """Apply the platform-wide limit to all public AutoPost copy."""
    from auctions.manual_hashtag_validation import (
        validate_manual_hashtags,
    )

    values = []

    for language in ("en", "es", "pt"):
        draft = translations[language]
        values.extend([
            draft["title"],
            draft["content"],
        ])

    validate_manual_hashtags(*values)
