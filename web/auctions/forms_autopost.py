from django import forms
from django.utils.translation import gettext_lazy as _

from auctions.models import AutoPostConfiguration
from auctions.ai_services.autopost_suffixes import CAMPAIGN_ORDER


class AutoPostConfigurationForm(forms.ModelForm):

    interval_hours = forms.TypedChoiceField(
        label=_("Publishing interval"),
        choices=[
            (24, _("Every 24 hours")),
            (36, _("Every 36 hours")),
            (48, _("Every 48 hours")),
            (72, _("Every 72 hours")),
        ],
        coerce=int,
    )

    approved_hashtags = forms.CharField(
        label=_("Approved hashtags"),
        help_text=_("Enter 6 to 12 unique hashtags separated by commas."),
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=1000,
    )

    enabled_campaigns = forms.MultipleChoiceField(
        label=_("Campaigns"),
        choices=[(key, key.replace("_", " ").title())
                 for key in CAMPAIGN_ORDER],
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = AutoPostConfiguration
        fields = [
            "personality",
            "interval_hours",
            "cta_every",
            "approved_hashtags",
            "enabled_campaigns",
            "custom_cta_title",
            "custom_cta_url",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["personality"].choices = [
            (value, label)
            for value, label in AutoPostConfiguration.PERSONALITY_CHOICES
            if value != "random"
        ]

        if not self.is_bound:
            self.initial["approved_hashtags"] = ", ".join(
                self.instance.approved_hashtags or []
            )

    def clean_approved_hashtags(self):
        tags = [
            value.strip().lstrip("#")
            for value in self.cleaned_data["approved_hashtags"].split(",")
            if value.strip()
        ]

        if not 6 <= len(tags) <= 12:
            raise forms.ValidationError(
                _("Provide 6 to 12 unique hashtags.")
            )

        return tags
