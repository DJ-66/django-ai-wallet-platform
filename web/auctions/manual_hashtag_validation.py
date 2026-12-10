"""Manual publication hashtag validation."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from .hashtags import extract_hashtag_names

MAX_MANUAL_HASHTAGS = 6


def validate_manual_hashtags(*values):
    names = extract_hashtag_names(
        " ".join(str(value or "") for value in values)
    )
    if len(names) > MAX_MANUAL_HASHTAGS:
        raise ValidationError(
            _("You may use at most 6 unique hashtags."),
            code="too_many_hashtags",
        )
