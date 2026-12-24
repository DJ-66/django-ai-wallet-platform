"""Public pay-per-post AutoPoster settings."""

from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from auctions.ai_services.autopost_suffixes import CAMPAIGN_ORDER


class PublicAutoPostForm(forms.Form):

    personality = forms.ChoiceField(
        label=_("Personality"),
        choices=[
            ("flirty", _("Flirty")),
            ("snarky", _("Snarky")),
            ("savage", _("Savage")),
            ("dominatrix", _("Dominatrix")),
            ("friendly", _("Friendly")),
            ("random", _("Random — All Personalities")),
        ],
        initial="friendly",
    )

    approved_hashtags = forms.CharField(
        label=_("Approved hashtags"),
        help_text=_("Enter exactly 6 unique hashtags separated by spaces, commas or new lines."),
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=1000,
    )

    cta_every = forms.IntegerField(
        label=_("Custom promotion frequency"),
        help_text=_("Use your custom link every N posts when selected. Selected FANZ campaigns rotate on all other posts."),
        min_value=1,
        max_value=10,
        initial=3,
    )

    enabled_campaigns = forms.MultipleChoiceField(
        label=_("Optional campaigns"),
        choices=[
            ("founder", _("Founder accounts")),
            ("credits", _("FANZ Credits")),
            ("autopost", _("AutoPoster")),
            ("custom", _("Custom link")),
        ],
        widget=forms.CheckboxSelectMultiple(
            attrs={"class": "ap-campaign-options"},
        ),
        required=False,
    )

    custom_cta_title = forms.CharField(
        label=_("Custom promotion title"),
        max_length=200,
        required=False,
    )

    custom_cta_url = forms.URLField(
        label=_("Custom promotion link"),
        max_length=500,
        required=False,
    )

    confirmed = forms.BooleanField(
        label=_(
            "I authorize automatic charges of 3 credits for eligible "
            "Founder accounts or 5 credits for standard accounts "
            "for each successful AutoPoster publication."
        ),
        required=True,
        widget=forms.CheckboxInput(attrs={
            "form": "ap-publishing-form",
        }),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if (
            getattr(settings, "FANZ_AFFILIATE_ACCRUAL_ENABLED", False)
            and getattr(
                settings, "FANZ_AFFILIATE_PRESENTATION_ENABLED", False
            )
        ):
            campaigns = self.fields["enabled_campaigns"]

            campaigns.choices = [
                ("founder", _("Founder accounts — 10% / sale")),
                ("credits", _("FANZ Credits — 10% / sale")),
                ("autopost", _("AutoPoster — 1 CR / referred post")),
                ("custom", _("Custom link")),
            ]

            if getattr(
                settings, "FANZ_AFFILIATE_SETTLEMENT_ENABLED", False
            ):
                campaigns.help_text = _(
                    "Rewards apply to eligible referrals."
                )
            else:
                campaigns.help_text = _(
                    "Rewards apply to eligible referrals. "
                    "Payouts are not yet enabled."
                )

    def as_p_without_consent(self):
        context = self.get_context()
        context["fields"] = [
            (field, errors)
            for field, errors in context["fields"]
            if field.name != "confirmed"
        ]
        return self.render(
            self.template_name_p,
            context=context,
        )

    def clean_approved_hashtags(self):
        import re

        tags = [
            item.strip().lstrip("#")
            for item in re.split(
                r"[,\s]+",
                self.cleaned_data["approved_hashtags"],
            )
            if item.strip()
        ]

        if (
            len(tags) != 6
            or any(
                re.fullmatch(r"[A-Za-z0-9_]{1,50}", tag) is None
                for tag in tags
            )
            or len({tag.casefold() for tag in tags}) != len(tags)
        ):
            raise forms.ValidationError(
                _("Provide exactly 6 unique valid hashtags.")
            )

        return tags


from PIL import Image
from auctions.forms import MultipleFileInput
from auctions.platform_media_forms import (
    PlatformMediaFileField,
    PlatformMediaUploadForm,
)


class PublicAutoPostMediaFileField(PlatformMediaFileField):

    def clean(self, data, initial=None):
        if isinstance(data, (list, tuple)) and len(data) > 10:
            raise forms.ValidationError(
                _("Upload a maximum of 10 images at once.")
            )

        return super().clean(data, initial)


class PublicAutoPostMediaForm(PlatformMediaUploadForm):

    images = PublicAutoPostMediaFileField(
        required=True,
        widget=MultipleFileInput(
            attrs={
                "accept": (
                    "image/jpeg,image/png,"
                    "image/webp,image/avif"
                ),
            }
        ),
        label=_("Upload images"),
    )

    def clean_images(self):
        uploads = self.cleaned_data["images"]

        if sum(image.size for image in uploads) > 60 * 1024 * 1024:
            raise forms.ValidationError(
                _("The total upload batch must be 60 MB or smaller.")
            )

        try:
            return super().clean_images()

        except Image.DecompressionBombError:
            raise forms.ValidationError(
                _("One of the images exceeds safe image dimensions.")
            )


class PublicAutoPostMediaStateForm(forms.Form):
    asset_id = forms.IntegerField(
        min_value=1,
        max_value=9223372036854775807,
    )

    state = forms.ChoiceField(
        choices=[
            ("activate", _("Activate")),
            ("deactivate", _("Deactivate")),
        ],
    )
