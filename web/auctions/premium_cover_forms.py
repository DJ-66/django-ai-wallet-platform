"""Validated creator-controlled premium marketing artwork."""

from io import BytesIO
from uuid import uuid4

from django import forms
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext_lazy as _

from PIL import Image, ImageOps, UnidentifiedImageError

from auctions.models import PremiumPostCover


MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_ARTWORK_DIMENSION = 2000


class PremiumArtworkField(forms.ImageField):

    def to_python(self, data):
        if data and getattr(data, "size", 0) > MAX_UPLOAD_BYTES:
            raise forms.ValidationError(
                _("Cover artwork must be 10 MB or smaller.")
            )

        try:
            return super().to_python(data)
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ):
            raise forms.ValidationError(
                _("Cover artwork is too large.")
            )


class PremiumPostCoverForm(forms.ModelForm):

    artwork = PremiumArtworkField(
        required=False,
        label=_("Shared cover artwork"),
        widget=forms.FileInput(
            attrs={
                "accept": "image/jpeg,image/png,image/webp",
            }
        ),
    )

    public_artwork_consent = forms.BooleanField(
        required=False,
        label=_(
            "I understand this artwork can be viewed "
            "before the premium post is unlocked."
        ),
    )

    title_size = forms.IntegerField(
        min_value=32,
        max_value=96,
        initial=56,
        label=_("Cover title size"),
    )

    artwork_zoom = forms.IntegerField(
        min_value=100,
        max_value=300,
        initial=100,
        label=_("Artwork zoom"),
    )

    artwork_position_x = forms.IntegerField(
        min_value=0,
        max_value=100,
        initial=50,
        label=_("Horizontal position"),
    )

    artwork_position_y = forms.IntegerField(
        min_value=0,
        max_value=100,
        initial=50,
        label=_("Vertical position"),
    )

    class Meta:
        model = PremiumPostCover

        fields = [
            "artwork",
            "show_text",
            "text_position",
            "title_size",
            "artwork_zoom",
            "artwork_position_x",
            "artwork_position_y",
            "title_en",
            "subtitle_en",
            "title_es",
            "subtitle_es",
            "title_pt",
            "subtitle_pt",
        ]

    def clean(self):
        cleaned = super().clean()

        if (
            self.files.get(self.add_prefix("artwork"))
            and not cleaned.get("public_artwork_consent")
        ):
            self.add_error(
                "public_artwork_consent",
                _("Confirm that this artwork may be displayed before purchase."),
            )

        return cleaned

    def clean_artwork(self):
        artwork = self.cleaned_data.get("artwork")

        if not isinstance(artwork, UploadedFile):
            if self.instance.pk and self.instance.artwork:
                return self.instance.artwork

            raise forms.ValidationError(
                _("Upload cover artwork.")
            )

        try:
            artwork.seek(0)

            with Image.open(artwork) as source:
                if source.format not in ("JPEG", "PNG", "WEBP"):
                    raise forms.ValidationError(
                        _("Supported formats: JPEG, PNG and WebP.")
                    )

                width, height = source.size

                if width * height > MAX_IMAGE_PIXELS:
                    raise forms.ValidationError(
                        _("Artwork must be 25 megapixels or smaller.")
                    )

                if getattr(source, "is_animated", False):
                    raise forms.ValidationError(
                        _("Upload a still cover image.")
                    )

                source.load()

                image = ImageOps.exif_transpose(source)
                image.thumbnail(
                    (
                        MAX_ARTWORK_DIMENSION,
                        MAX_ARTWORK_DIMENSION,
                    ),
                    Image.Resampling.LANCZOS,
                )

                # Build a fresh pixel-only image to discard metadata.
                rgba = image.convert("RGBA")
                normalized = Image.new("RGB", rgba.size, "white")
                normalized.paste(rgba, mask=rgba.getchannel("A"))

                buffer = BytesIO()

                normalized.save(
                    buffer,
                    format="WEBP",
                    quality=88,
                )

        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            OSError,
            ValueError,
        ):
            raise forms.ValidationError(
                _("Upload valid cover artwork.")
            )

        return ContentFile(
            buffer.getvalue(),
            name=f"{uuid4().hex}.webp",
        )
