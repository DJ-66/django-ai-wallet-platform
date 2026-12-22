from django import forms
from django.core.validators import URLValidator
from django.forms.widgets import ClearableFileInput
from django.utils.translation import gettext_lazy as _
from core.image_utils import process_fanz_image_upload

from .models import BusinessListing, BusinessUpdate, BusinessMedia

class BusinessImageInput(ClearableFileInput):
    template_name = "businesses/widgets/business_image_input.html"

class BusinessListingAdminForm(forms.ModelForm):
    class Meta:
        model = BusinessListing
        fields = "__all__"

    def clean_hero_image(self):
        image = self.cleaned_data.get("hero_image")

        if not image:
            return image

        existing_image = getattr(self.instance, "hero_image", None)

        if (
            self.instance.pk
            and existing_image
            and image == existing_image
        ):
            return image

        return process_fanz_image_upload(
            image,
            platform_footer=True,
            max_width=1600,
            max_height=1600,
            quality=90,
        )



class BusinessListingForm(forms.ModelForm):

    website_url = forms.URLField(
        required=False,
        max_length=200,
        label=_("Website URL"),
        assume_scheme="https",
        validators=[URLValidator(schemes=["http", "https"])],
        widget=forms.TextInput(attrs={
            "placeholder": "example.com",
            "autocomplete": "url",
            "inputmode": "url",
        }),
    )

    listing_origin = forms.ChoiceField(
        label=_("Who is this listing for?"),
        choices=[
            ("own", _("This is my business")),
            ("idbd", _("Created for another business")),
        ],
        widget=forms.RadioSelect,
        initial="own",
        required=True,
    )

    tos_accepted = forms.BooleanField(
        required=True,
        label=_("I accept the FANZ Terms of Service"),
        error_messages={
            "required": _(
                "You must accept the FANZ Terms of Service "
                "before creating your business."
            ),
        },
    )

    def __init__(self, *args, **kwargs):
        is_edit = kwargs.pop("is_edit", False)
        is_community_claim = kwargs.pop("is_community_claim", False)
        super().__init__(*args, **kwargs)

        if is_edit:
            self.fields.pop("tos_accepted", None)
        if is_edit or is_community_claim:
            self.fields.pop("listing_origin", None)
        else:
            self.order_fields(["listing_origin"])

    class Meta:
        model = BusinessListing
        fields = [
            "name",
            "industry",
            "description",
            "hero_image",
            "city",
            "country",
            "website_url",
            "phone",
            "email",
            "opening_hours",
        ]
        labels = {
            "name": _("Name"),
            "industry": _("Industry"),
            "description": _("Description"),
            "hero_image": _("Business cover image"),
            "city": _("City"),
            "country": _("Country"),
            "website_url": _("Website URL"),
            "phone": _("Phone"),
            "email": _("Email"),
            "opening_hours": _("Opening hours"),
        }

        widgets = {
            "name": forms.TextInput(
                attrs={
                    "placeholder": _("Business name"),
                    "autocomplete": "organization",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "rows": 6,
                    "placeholder": _(
                        "Tell people about your business, services, "
                        "and what makes it special."
                    ),
                }
            ),
             "hero_image": BusinessImageInput(
                 attrs={
                 "accept": "image/*,.jpg,.jpeg,.png,.webp,.avif",
                }
            ),

            "city": forms.TextInput(
                attrs={
                    "placeholder": _("City"),
                    "autocomplete": "address-level2",
                }
            ),
            "country": forms.TextInput(
                attrs={
                    "placeholder": _("Country"),
                    "autocomplete": "country-name",
                }
            ),
            "phone": forms.TextInput(
                attrs={
                    "placeholder": _("Business phone"),
                    "autocomplete": "tel",
                }
            ),
            "opening_hours": forms.Textarea(
                attrs={"rows": 3},
            ),
            "email": forms.EmailInput(
                attrs={
                    "placeholder": _("Business email"),
                    "autocomplete": "email",
                }
            ),
        }

    def clean_hero_image(self):
        image = self.cleaned_data.get("hero_image")

        if not image:
            return image

        existing_image = getattr(self.instance, "hero_image", None)

        if (
            self.instance.pk
            and existing_image
            and image == existing_image
        ):
            return image

        return process_fanz_image_upload(
            image,
            platform_footer=True,
            max_width=1600,
            max_height=1600,
            quality=90,
        )

class BusinessUpdateForm(forms.ModelForm):
    class Meta:
        model = BusinessUpdate
        fields = [
            "title",
            "body",
            "image",
            "is_featured",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": _("Update title"),
                }
            ),
            "body": forms.Textarea(
                attrs={
                    "rows": 6,
                    "placeholder": _(
                        "Share news, specials, announcements, "
                        "or anything happening at your business."
                    ),
                }
            ),
            "image": forms.ClearableFileInput(
                attrs={
                    "accept": "image/*,.jpg,.jpeg,.png,.webp,.avif",
                }
            ),
        }

    def clean_image(self):
        image = self.cleaned_data.get("image")

        if not image:
            return image

        return process_fanz_image_upload(
            image,
            platform_footer=True,
            max_width=1600,
            max_height=1600,
            quality=90,
        )

    def clean(self):
        cleaned_data = super().clean()
        from auctions.manual_hashtag_validation import (
            validate_manual_hashtags,
        )
        validate_manual_hashtags(
            cleaned_data.get("title"),
            cleaned_data.get("body"),
        )
        return cleaned_data

class BusinessUpdateAdminForm(forms.ModelForm):
    class Meta:
        model = BusinessUpdate
        fields = "__all__"

    def clean_image(self):
        image = self.cleaned_data.get("image")

        if not image:
            return image

        existing_image = getattr(self.instance, "image", None)

        if (
            self.instance.pk
            and existing_image
            and image == existing_image
        ):
            return image

        return process_fanz_image_upload(
            image,
            platform_footer=True,
            max_width=1600,
            max_height=1600,
            quality=90,
        )

    def clean(self):
        cleaned_data = super().clean()
        from auctions.manual_hashtag_validation import (
            validate_manual_hashtags,
        )
        validate_manual_hashtags(
            cleaned_data.get("title"),
            cleaned_data.get("body"),
        )
        return cleaned_data


class MultipleBusinessImageInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleBusinessImageField(forms.ImageField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault(
            "widget",
            MultipleBusinessImageInput(
                attrs={
                    "accept": "image/*,.jpg,.jpeg,.png,.webp,.avif",
                }
            ),
        )
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_image_clean = super().clean

        if isinstance(data, (list, tuple)):
            return [
                single_image_clean(image, initial)
                for image in data
            ]

        if data:
            return [single_image_clean(data, initial)]

        return []


class BusinessMediaForm(forms.ModelForm):
    images = MultipleBusinessImageField(
        required=True,
    )

    class Meta:
        model = BusinessMedia
        fields = []

    def clean_images(self):
        images = self.cleaned_data.get("images", [])

        if len(images) > 8:
            raise forms.ValidationError(
                _("You may upload a maximum of 8 images at once.")
            )

        processed_images = []

        for image in images:
            processed_images.append(
                process_fanz_image_upload(
                    image,
                    platform_footer=True,
                    max_width=1600,
                    max_height=1600,
                    quality=90,
                )
            )

        return processed_images
