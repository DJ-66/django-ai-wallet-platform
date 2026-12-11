"""Original content editing for existing FANZ posts."""

from django import forms
from django.utils.translation import gettext_lazy as _

from auctions.models import FeedPost
from auctions.manual_hashtag_validation import (
    validate_manual_hashtags,
)


class OriginalPostEditForm(forms.ModelForm):
    """Edit canonical text without changing media or commerce fields."""

    class Meta:
        model = FeedPost
        fields = ("title", "content")

        labels = {
            "title": _("Original title"),
            "content": _("Original content"),
        }

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "maxlength": 120,
                }
            ),
            "content": forms.Textarea(
                attrs={
                    "rows": 8,
                    "maxlength": 2500,
                }
            ),
        }

    def clean(self):
        cleaned = super().clean()

        validate_manual_hashtags(
            cleaned.get("title"),
            cleaned.get("content"),
        )

        return cleaned
