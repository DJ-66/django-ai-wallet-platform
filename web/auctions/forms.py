import secrets
from django import forms
from .models import FeedPost, FeedPostMedia
from core.image_utils import process_fanz_image_upload
from django.contrib.auth.models import User
from django.utils.translation import gettext_lazy as _
from PIL import Image, UnidentifiedImageError
from .models import (
    DirectMessage,
    Event,
    FeedPost,
    FeedPostTranslation,
    UserProfile,
    UserProfileTranslation,
    PaymentQRPreset,
)

class PlatformAccountForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label=_("Username"),
    )

    display_name = forms.CharField(
        max_length=80,
        required=False,
        label=_("Display name"),
    )

    def clean_username(self):
        username = self.cleaned_data["username"].strip()

        if User.objects.filter(
            username__iexact=username
        ).exists():
            raise forms.ValidationError(
                _("This username already exists.")
            )

        return username


class EventForm(forms.ModelForm):
    recurrence_frequency = forms.ChoiceField(
        label=_("Repeat event"),
        choices=[
            ("once", _("One time")),
            ("daily", _("Daily")),
            ("weekly", _("Weekly")),
            ("monthly", _("Monthly")),
        ],
        required=False,
        initial="once",
    )

    recurrence_weekdays = forms.MultipleChoiceField(
        label=_("Repeat on"),
        required=False,
        choices=[
            ("0", _("Monday")),
            ("1", _("Tuesday")),
            ("2", _("Wednesday")),
            ("3", _("Thursday")),
            ("4", _("Friday")),
            ("5", _("Saturday")),
            ("6", _("Sunday")),
        ],
        widget=forms.CheckboxSelectMultiple,
    )

    recurrence_until = forms.DateField(
        label=_("Repeat until"),
        required=False,
        help_text=_("Leave blank to repeat indefinitely."),
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    discussion_enabled = forms.TypedChoiceField(
        label=_("Community discussion"),
        choices=[
            ("True", _("Enabled")),
            ("False", _("Disabled")),
        ],
        coerce=lambda value: value == "True",
        required=False,
        empty_value=None,
        initial=True,
    )


    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)

        # Localize the visible event form without changing stored values.
        from django.utils.translation import get_language

        lang = (get_language() or "en").split("-")[0]
        translations = {
            "es": {
                "Business": "Negocio",
                "Event type": "Tipo de evento",
                "Title": "Título",
                "Description": "Descripción",
                "Start at": "Fecha y hora de inicio",
                "End at": "Fecha y hora de finalización",
                "Location": "Ubicación",
                "Image": "Imagen",
                "General": "General",
                "Promotion": "Promoción",
                "Live Music": "Música en vivo",
                "Food": "Gastronomía",
                "Community": "Comunidad",
                "Private": "Privado",
                "Holiday": "Festividad",
                "Event title...": "Título del evento...",
                "Describe the event...": "Describe el evento...",
                "Event location...": "Ubicación del evento...",
            },
            "pt": {
                "Business": "Empresa",
                "Event type": "Tipo de evento",
                "Title": "Título",
                "Description": "Descrição",
                "Start at": "Data e hora de início",
                "End at": "Data e hora de término",
                "Location": "Localização",
                "Image": "Imagem",
                "General": "Geral",
                "Promotion": "Promoção",
                "Live Music": "Música ao vivo",
                "Food": "Gastronomia",
                "Community": "Comunidade",
                "Private": "Privado",
                "Holiday": "Feriado",
                "Event title...": "Título do evento...",
                "Describe the event...": "Descreva o evento...",
                "Event location...": "Local do evento...",
            },
        }
        tr = translations.get(lang, {})

        for name, field in self.fields.items():
            english_label = {
                "business": "Business",
                "event_type": "Event type",
                "title": "Title",
                "description": "Description",
                "start_at": "Start at",
                "end_at": "End at",
                "location": "Location",
                "image": "Image",
            }.get(name)
            if english_label:
                field.label = tr.get(english_label, english_label)

        event_type_field = self.fields.get("event_type")
        if event_type_field:
            event_type_field.choices = [
                (value, tr.get(str(label), str(label)))
                for value, label in event_type_field.choices
            ]

        for name, english in {
            "title": "Event title...",
            "description": "Describe the event...",
            "location": "Event location...",
        }.items():
            if name in self.fields:
                self.fields[name].widget.attrs["placeholder"] = tr.get(
                    english, english
                )


        business_field = self.fields.get("business")

        if business_field is None:
            return

        if self.user and self.user.is_authenticated:
            business_field.queryset = business_field.queryset.filter(
                owner=self.user,
                is_active=True,
            )

            if (
                self.instance.pk
                and self.instance.business_id
                and self.instance.creator_id != self.user.pk
            ):
                business_field.disabled = True

        else:
            business_field.queryset = business_field.queryset.none()

    class Meta:
        model = Event
        fields = [
            "business",
            "event_type",
            "title",
            "description",
            "start_at",
            "end_at",
            "recurrence_frequency",
            "recurrence_weekdays",
            "recurrence_until",
            "discussion_enabled",
            "location",
            "image",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": _("Event title..."),
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "rows": 5,
                    "placeholder": _("Describe the event..."),
                }
            ),
            "start_at": forms.DateTimeInput(
                format="%Y-%m-%dT%H:%M",
                attrs={
                    "type": "datetime-local",
                }
            ),
            "end_at": forms.DateTimeInput(
                format="%Y-%m-%dT%H:%M",
                attrs={
                    "type": "datetime-local",
                }
            ),
            "location": forms.TextInput(
                attrs={
                    "placeholder": _("Event location..."),
                }
            ),

            "image": forms.ClearableFileInput(
                attrs={
                    "accept": "image/jpeg,image/png,image/webp",
                }
            ),
        }

    def clean_image(self):
        image = self.cleaned_data.get("image")

        if not image:
            return image

        username = None

        if self.user and self.user.is_authenticated:
            username = self.user.username

        return process_fanz_image_upload(
            image,
            username=username,
            watermark=False,
        )

    def clean(self):
        cleaned_data = super().clean()

        start_at = cleaned_data.get("start_at")
        end_at = cleaned_data.get("end_at")

        if start_at and end_at and end_at < start_at:
            self.add_error(
                "end_at",
                _("End time cannot be earlier than start time."),
            )

        from auctions.manual_hashtag_validation import (
            validate_manual_hashtags,
        )
        validate_manual_hashtags(
            cleaned_data.get("title"),
            cleaned_data.get("description"),
        )

        from datetime import timedelta
        from django.utils import timezone

        frequency = (
            cleaned_data.get("recurrence_frequency")
            or self.instance.recurrence_frequency
            or "once"
        )

        days = [
            int(value)
            for value in cleaned_data.get("recurrence_weekdays", [])
        ]

        until = cleaned_data.get("recurrence_until")

        cleaned_data["recurrence_frequency"] = frequency
        cleaned_data["recurrence_weekdays"] = (
            days if frequency == "weekly" else []
        )

        if cleaned_data.get("discussion_enabled") is None:
            cleaned_data["discussion_enabled"] = (
                self.instance.discussion_enabled
            )

        if frequency == "once":
            cleaned_data["recurrence_until"] = None

        elif start_at:
            first = timezone.localtime(start_at)

            if not end_at:
                self.add_error(
                    "end_at",
                    _("Repeating events require an end time."),
                )
            else:
                finish = timezone.localtime(end_at)

                duration = (
                    finish.replace(tzinfo=None)
                    - first.replace(tzinfo=None)
                )

                if not timedelta(0) < duration <= timedelta(days=1):
                    self.add_error(
                        "end_at",
                        _("Each occurrence must last no more than 24 hours."),
                    )

            if frequency == "weekly" and first.weekday() not in days:
                self.add_error(
                    "recurrence_weekdays",
                    _("Select the weekday of the first event."),
                )

            if until and until < first.date():
                self.add_error(
                    "recurrence_until",
                    _("Repeat-until date cannot precede the first event."),
                )

        return cleaned_data

class MultipleFeedMediaInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFeedMediaField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault(
            "widget",
            MultipleFeedMediaInput(
                attrs={
                    "accept": (
                        "image/*,"
                        "video/mp4,"
                        "audio/mpeg,"
                        "application/pdf,"
                        ".jpg,.jpeg,.png,.webp,.avif,.mp4,.mp3,.pdf"
                    ),
                }
            ),
        )
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean

        if isinstance(data, (list, tuple)):
            return [
                single_file_clean(uploaded_file, initial)
                for uploaded_file in data
            ]

        if data:
            return [single_file_clean(data, initial)]

        return []

class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class FeedPostForm(forms.ModelForm):
    profile_visibility_version = forms.CharField(
        required=False,
        initial="1",
        widget=forms.HiddenInput,
    )

    def clean_profile_visibility_version(self):
        value = self.cleaned_data.get(
            "profile_visibility_version", ""
        )

        if value not in ("", "1"):
            raise forms.ValidationError(
                _("Invalid visibility selection.")
            )

        return value

    def save(self, commit=True):
        post = super().save(commit=False)

        if self.cleaned_data.get(
            "profile_visibility_version"
        ) == "1":
            post.profile_only = not (
                post.is_public or post.is_paid
            )

        if commit:
            post.save()
            self.save_m2m()

        return post

    alltags_requested = forms.BooleanField(
        required=False,
        initial=False,
        label=_("#allTags — Promote Everywhere"),
    )

    MEDIA_TYPE_CHOICES = (
        (FeedPostMedia.MEDIA_TYPE_IMAGE, _("Images")),
        (FeedPostMedia.MEDIA_TYPE_VIDEO, _("Videos")),
        (FeedPostMedia.MEDIA_TYPE_AUDIO, _("Audio")),
        (FeedPostMedia.MEDIA_TYPE_PDF, _("PDF (Max 1)")),
    )

    media_type = forms.ChoiceField(
        choices=MEDIA_TYPE_CHOICES,
        widget=forms.RadioSelect(
            attrs={
                "class": "feed-media-type-input",
        }
    ),
        initial=FeedPostMedia.MEDIA_TYPE_IMAGE,
        required=True,
        label=_("Media type"),
)

    images = MultipleFeedMediaField(
        required=False,
        widget=MultipleFileInput(
            attrs={
                "class": "feed-image-input",
        }
    ),
)

    def __init__(self, *args, **kwargs):
        self.current_username = kwargs.pop("current_username", None)
        self.enforce_manual_hashtag_limit = kwargs.pop(
            "enforce_manual_hashtag_limit", False
        )
        super().__init__(*args, **kwargs)

    class Meta:
        model = FeedPost
        fields = [
            "title",
            "content",
            "is_public",
            "is_paid",
            "unlock_price",
        ]

        widgets = {
            "title": forms.TextInput(attrs={
                "placeholder": _("Post title..."),
                "class": "feed-post-title-input",
            }),

            "content": forms.Textarea(attrs={
                "rows": 4,
                "placeholder": _("What's happening?"),
            }),
        }



    def clean_images(self):
        uploaded_files = self.cleaned_data.get("images", [])
        is_paid = self.cleaned_data.get("is_paid", False)
        unlock_price = self.cleaned_data.get("unlock_price") or 0

        pdf_files = [
            uploaded_file
            for uploaded_file in uploaded_files
            if (
                getattr(uploaded_file, "content_type", "")
                or ""
            ).lower() == "application/pdf"
        ]

        if len(pdf_files) > 1:
            raise forms.ValidationError(
                (
                    "PDF posts support one document. "
                    "Create a separate post for each additional PDF."
            )
        )

        media_type = self.cleaned_data.get("media_type")

        if media_type == FeedPostMedia.MEDIA_TYPE_PDF:
            if len(uploaded_files) > 1:
                raise forms.ValidationError(
                (
                        "PDF posts support one document. "
                        "Create a separate post for each additional PDF."
                )
            )
        else:
            max_files = (
                8
                if is_paid and unlock_price >= 250
                else 3
            )

            if len(uploaded_files) > max_files:
                raise forms.ValidationError(
                    (
                        f"You may upload a maximum of {max_files} files "
                        "for this post."
                    )
                )

        allowed_image_types = {
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/avif",
        }

        allowed_audio_types = {
            "audio/mpeg",
            "audio/mp3",
        }

        max_image_size = 64 * 1024 * 1024
        max_video_size = 250 * 1024 * 1024
        max_audio_size = 50 * 1024 * 1024
        max_pdf_size = 50 * 1024 * 1024
        max_image_pixels = 50_000_000

        cleaned_media = []

        for uploaded_file in uploaded_files:
            content_type = (
                getattr(uploaded_file, "content_type", "")
                or ""
            ).lower()

            file_size = getattr(uploaded_file, "size", 0)

            if content_type in allowed_image_types:
                if file_size > max_image_size:
                    raise forms.ValidationError(
                        "Each image must be 64 MB or smaller."
                    )

                try:
                    uploaded_file.seek(0)

                    with Image.open(uploaded_file) as image:
                        width, height = image.size

                    if width * height > max_image_pixels:
                        raise forms.ValidationError(
                            "Each image must be 50 megapixels or smaller."
                        )

                except UnidentifiedImageError:
                    raise forms.ValidationError(
                        (
                            "One of the uploaded image files is invalid "
                            "or unsupported."
                        )
                    )
                except OSError:
                    raise forms.ValidationError(
                        (
                            "One of the uploaded image files "
                            "could not be read."
                        )
                    )
                finally:
                    uploaded_file.seek(0)

                processed_file = process_fanz_image_upload(
                    uploaded_file,
                    footer_text=f"❤ Fanz.to/{self.current_username}",
                    max_width=1600,
                    max_height=1600,
                    quality=90,
                )

                cleaned_media.append(
                    {
                        "file": processed_file,
                        "media_type": FeedPostMedia.MEDIA_TYPE_IMAGE,
                    }
                )

                continue

            if content_type == "video/mp4":
                if not is_paid:
                    raise forms.ValidationError(
                        (
                            "MP4 video uploads are available only "
                            "for Premium posts."
                        )
                    )

                if file_size > max_video_size:
                    raise forms.ValidationError(
                        "Each MP4 video must be 250 MB or smaller."
                    )

                cleaned_media.append(
                    {
                        "file": uploaded_file,
                        "media_type": FeedPostMedia.MEDIA_TYPE_VIDEO,
                    }
                )

                continue

            if content_type in allowed_audio_types:
                if not is_paid:
                    raise forms.ValidationError(
                        (
                            "MP3 audio uploads are available only "
                            "for Premium posts."
                        )
                    )

                if file_size > max_audio_size:
                    raise forms.ValidationError(
                        "Each MP3 audio file must be 50 MB or smaller."
                    )

                cleaned_media.append(
                    {
                        "file": uploaded_file,
                        "media_type": FeedPostMedia.MEDIA_TYPE_AUDIO,
                    }
                )

                continue

            if content_type == "application/pdf":
                if not is_paid:
                    raise forms.ValidationError(
                        (
                            "PDF uploads are available only "
                            "for Premium posts."
                        )
                    )

                if file_size > max_pdf_size:
                    raise forms.ValidationError(
                        "Each PDF must be 50 MB or smaller."
                    )

                cleaned_media.append(
                    {
                        "file": uploaded_file,
                        "media_type": FeedPostMedia.MEDIA_TYPE_PDF,
                    }
                )

                continue

            raise forms.ValidationError(
                (
                    f"Unsupported file type: {uploaded_file.name}. "
                    "Upload a JPEG, PNG, WebP, AVIF, MP4, MP3, or PDF."
                )
            )

        return cleaned_media

    def clean(self):
        cleaned_data = super().clean()

        from auctions.manual_hashtag_validation import (
            validate_manual_hashtags,
        )

        if self.enforce_manual_hashtag_limit:
            validate_manual_hashtags(
                cleaned_data.get("title"),
                cleaned_data.get("content"),
            )

        if cleaned_data.get("is_paid") and not cleaned_data.get("images"):
            from auctions.templatetags.youtube_media import (
                extract_youtube_media,
            )

            if extract_youtube_media(cleaned_data.get("content", "")):
                self.add_error(
                    "is_paid",
                    _(
                        "YouTube videos and playlists are free to watch. "
                        "Upload media directly to FANZ to publish premium content."
                    ),
                )

        return cleaned_data

class FeedPostTranslationForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        post = getattr(self.instance, "post", None)

        if post is not None and post.is_paid:
            self.fields.pop("image", None)

    class Meta:
        model = FeedPostTranslation
        fields = [
            "title",
            "content",
            "image",
        ]

        labels = {
            "title": _("Title"),
            "content": _("Content"),
            "image": _("Localized cover image"),
        }

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": _("Localized post title..."),
                }
            ),
            "content": forms.Textarea(
                attrs={
                    "rows": 6,
                    "placeholder": _("Localized post content..."),
                }
            ),
            "image": forms.ClearableFileInput(
                attrs={
                    "accept": "image/jpeg,image/png,image/webp",
                }
            ),
        }


    def clean_image(self):
        image = self.cleaned_data.get("image")

        if not image:
            return image

        # Existing stored images are already validated.
        if not hasattr(image, "size"):
            return image

        max_size = 10 * 1024 * 1024
        max_pixels = 25_000_000

        if image.size > max_size:
            raise forms.ValidationError(
                _("Localized images must be 10 MB or smaller.")
            )

        try:
            image.seek(0)

            with Image.open(image) as img:
                image_format = img.format
                width, height = img.size
                img.verify()

            image.seek(0)

        except (UnidentifiedImageError, OSError, ValueError):
            raise forms.ValidationError(
                _("Upload a valid localized image.")
            )

        if image_format not in ("JPEG", "PNG", "WEBP"):
            raise forms.ValidationError(
                _("Supported formats are JPEG, PNG, and WebP.")
            )

        if width * height > max_pixels:
            raise forms.ValidationError(
                _("Localized images must be 25 megapixels or smaller.")
            )

        return image

    def clean(self):
        cleaned_data = super().clean()
        from auctions.manual_hashtag_validation import (
            validate_manual_hashtags,
        )
        validate_manual_hashtags(
            cleaned_data.get("title"),
            cleaned_data.get("content"),
        )
        return cleaned_data


class SignUpForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput)
    password_confirm = forms.CharField(widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ["username", "email", "password"]
    
    def clean_username(self):
        username = self.cleaned_data.get("username", "").strip()

        reserved_usernames = {
            "admin",
            "administrator",
            "support",
            "security",
            "official",
            "system",
            "moderator",
            "billing",
            "auctions",
            "discover",
            "help",
            "staff",
            "fanzofficial",
            "bitcoin",
            "dogecoin",
            "monero",
            "medititation",
            "ebook",
            "author",
            "coffee",
            "dating",
            "beachyoga",
            "beach",
            "Encarnacion",
            "python",
            "blockchain",
            "memecoin",
            "music",
            "audio",
            "t-shirt",
            "tshirt",
            "advertise",
            "influencer",
            "digitalnomad",
            "horror",
            "nudes",
            "pizza",
            "freelance",
            "gtwilson",
            "djjordan",
            "watchparty",
        }

        normalized_username = username.lower()

        # Reserve every 1–4 character handle for FANZ/platform use.
        if len(username) <= 4:
            raise forms.ValidationError(
                _(
                    "Usernames with 4 characters or fewer are reserved "
                    "for FANZ platform accounts."
                )
            )

        # Reserve important longer platform/system handles.
        if normalized_username in reserved_usernames:
            raise forms.ValidationError(
                _("This username is reserved for FANZ platform use.")
            )

        # Prevent case variations such as News / NEWS / news.
        if User.objects.filter(
            username__iexact=username
        ).exists():
            raise forms.ValidationError(
                _("This username is already taken.")
            )

        return username

    
    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip().lower()

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                _("An account with this email already exists.")
            )

        return email


class FounderFixedPriceListingForm(forms.Form):
    include_creator_coin_balance = forms.BooleanField(
        required=False,
        label=_(
            "Include current custom meme coin wallet balance"
        ),
        help_text=_(
            "The coin transfer is P2P on Sui. "
            "FANZ never receives or holds the custom meme coin. "
            "Marketplace fees are charged only in FANZ credits."
        ),
    )

    fixed_price_credits = forms.IntegerField(
        min_value=200,
        label=_("Fixed Price"),
        help_text=_(
            "Minimum 200 FANZ credits."
        ),
        widget=forms.NumberInput(
            attrs={
                "min": "200",
                "step": "1",
                "placeholder": "200",
            }
        ),
    )



class UserProfileForm(forms.ModelForm):
    SUI_MIN_CREDITS = 300

    class Meta:
        model = UserProfile
        fields = [
            "display_name",
            "bio",
            "avatar",
            "banner",
            "bank_qr_image",
            "payment_title_preset",
            "payment_subtitle_preset",
            "payment_message_preset",
            "sui_address",
            "location",
            "website",
            "youtube",
            "instagram",
            "x_url",
            "tiktok",
            "telegram",
            "whatsapp",
            "featured_link_1_label",
            "featured_link_1_url",
            "featured_link_2_label",
            "featured_link_2_url",
            "featured_link_3_label",
            "featured_link_3_url",
            "email_notifications_enabled",
            "email_notifications_enabled",
        ]

        labels = {
            "email_notifications_enabled": _(
                "Receive optional FANZ emails"
            ),
            "email_notifications_enabled": _(
                "Receive optional FANZ emails"
            ),
            "display_name": _("Display name"),
            "bio": _("Bio"),
            "avatar": _("Avatar"),
            "banner": _("Banner"),
            "bank_qr_image": _("Payment QR Code"),
            "location": _("Location"),
            "sui_address": _("Sui Wallet Address"),
            "website": _("Website"),

            # brand names stay as-is
            "youtube": "YouTube",
            "instagram": "Instagram",
            "x_url": "X.com",
            "tiktok": "TikTok",
            "telegram": "Telegram",
            "whatsapp": "WhatsApp",
            "featured_link_1_label":
                _("Featured link 1 label"),
            "featured_link_1_url":
                _("Featured link 1 URL"),
            "featured_link_2_label":
                _("Featured link 2 label"),
            "featured_link_2_url":
                _("Featured link 2 URL"),
            "featured_link_3_label":
                _("Featured link 3 label"),
            "featured_link_3_url":
                _("Featured link 3 URL"),
        }

    def __init__(
        self,
        *args,
        user=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        from django.db.models import Q
        from django.utils.translation import get_language

        language = get_language() or "en"

        optional_fields = (
            "bio",
            "location",
            "website",
            "youtube",
            "instagram",
            "x_url",
            "tiktok",
            "telegram",
            "whatsapp",
            "featured_link_1_label",
            "featured_link_1_url",
            "featured_link_2_label",
            "featured_link_2_url",
            "featured_link_3_label",
            "featured_link_3_url",
        )

        for name in optional_fields:
            self.fields[name].widget.attrs["placeholder"] = _(
                "Optional"
            )

        placement_fields = (
            (
                "payment_title_preset",
                "available_for_title",
                _("Payment card title"),
            ),
            (
                "payment_subtitle_preset",
                "available_for_subtitle",
                _("Payment card subtitle"),
            ),
            (
                "payment_message_preset",
                "available_for_bottom_message",
                _("Payment message"),
            ),
        )

        for name, placement, label in placement_fields:
            current_id = getattr(
                self.instance, f"{name}_id", None
            )

            eligible = Q(
                is_active=True,
                **{placement: True},
            )

            if current_id is not None:
                eligible |= Q(pk=current_id)

            field = self.fields[name]
            field.queryset = (
                PaymentQRPreset.objects.filter(eligible)
                .order_by("display_order", "pk")
            )
            field.label = label
            field.empty_label = _("Use saved text or default")
            field.required = False
            field.label_from_instance = (
                lambda preset: preset.get_text(language)
            )

            # Older profile submissions may omit new fields.
            # Preserve an existing selection in that case.
            if self.is_bound and self.add_prefix(name) not in self.data:
                field.disabled = True

        self.fields["email_notifications_enabled"].help_text = _(
            "Important account and transaction emails "
            "will continue even if you unsubscribe."
        )


        self.fields["email_notifications_enabled"].help_text = _(
            "Important account and transaction emails "
            "will continue even if you unsubscribe."
        )


        self.user = user
        self.sui_credit_balance = 0

        if user is not None:
            wallet = getattr(
                user,
                "bidwallet",
                None,
            )

            if wallet is not None:
                self.sui_credit_balance = int(
                    wallet.credits
                )

        self.sui_wallet_unlocked = (
            self.sui_credit_balance
            >= self.SUI_MIN_CREDITS
        )

        if not self.sui_wallet_unlocked:
            self.fields.pop(
                "sui_address",
                None,
            )
            return

        self.fields["sui_address"].help_text = _(
            "Enter once and FANZ will use this address "
            "for Sui tips, donations, custom meme coins, "
            "and @4char vending."
        )

        self.fields[
            "sui_address"
        ].widget.attrs.update({
            "placeholder": _("0x... (optional)"),
            "aria-describedby": (
                f"{self['sui_address'].auto_id}_minimum "
                f"{self['sui_address'].auto_id}_helptext"
            ),
            "autocomplete": "off",
            "spellcheck": "false",
        })

    def clean_whatsapp(self):
        from .profile_whatsapp import whatsapp_profile_url

        value = self.cleaned_data.get("whatsapp", "").strip()

        if not value:
            return ""

        if whatsapp_profile_url(value):
            return value

        # Do not block unrelated edits to existing profiles
        # solely because a legacy value is unsupported.
        if self.instance.pk and self.instance.whatsapp == value:
            return value

        raise forms.ValidationError(
            _(
                "Enter a WhatsApp telephone number, "
                "wa.me link or WhatsApp group invitation URL."
            )
        )

    def clean_sui_address(self):
        import re

        value = (
            self.cleaned_data
            .get("sui_address", "")
            .strip()
            .lower()
        )

        if not value:
            return ""

        if not re.fullmatch(
            r"0x[0-9a-f]{64}",
            value,
        ):
            raise forms.ValidationError(
                _(
                    "Enter a valid Sui wallet address "
                    "(0x followed by 64 hexadecimal "
                    "characters)."
                )
            )

        return value


class UserProfileTranslationForm(forms.ModelForm):
    class Meta:
        model = UserProfileTranslation
        fields = [
            "display_name",
            "bio",
            "payment_card_title",
            "payment_card_subtitle",
            "bank_payment_notes",
        ]

        labels = {
            "display_name": _("Display name"),
            "bio": _("Bio"),
            "payment_card_title": _("Payment card title"),
            "payment_card_subtitle": _("Payment card subtitle"),
            "bank_payment_notes": _("Payment instructions"),
        }

        widgets = {
            "bio": forms.Textarea(
                attrs={
                    "rows": 6,
                }
            ),
            "bank_payment_notes": forms.Textarea(
                attrs={
                    "rows": 6,
                }
            ),
        }


    def clean_avatar(self):
        image = self.cleaned_data.get("avatar")

        if not image:
            return image

        user_id = getattr(
            getattr(self.instance, "user", None),
            "id",
            "user",
        )

        token = secrets.token_hex(3)

        return process_fanz_image_upload(
            image,
            watermark=False,
            max_width=600,
            max_height=600,
            quality=86,
            output_name=f"avatar-{user_id}-{token}",
        )

    def clean_banner(self):
        image = self.cleaned_data.get("banner")

        if not image:
            return image

        user_id = getattr(
            getattr(self.instance, "user", None),
            "id",
            "user",
        )

        token = secrets.token_hex(3)

        return process_fanz_image_upload(
            image,
            watermark=False,
            max_width=1800,
            max_height=700,
            quality=86,
            output_name=f"banner-{user_id}-{token}",
        )

    def clean_bank_qr_image(self):
        image = self.cleaned_data.get("bank_qr_image")

        if not image:
            return image

        max_size = 10 * 1024 * 1024

        if image.size > max_size:
            raise forms.ValidationError(
                _("QR image file is too large. Maximum size is 10 MB.")
            )

        try:
            img = Image.open(image)
            original_format = img.format
            img.verify()
            image.seek(0)

        except (UnidentifiedImageError, OSError):
            raise forms.ValidationError(
                _("Upload a valid QR image file.")
            )

        if original_format not in ["JPEG", "PNG", "WEBP"]:
            raise forms.ValidationError(
                _("Supported QR image formats are JPG, PNG, and WebP.")
            )

        return image

class DirectMessageForm(forms.ModelForm):
    class Meta:
        model = DirectMessage
        fields = ["body"]

        widgets = {
            "body": forms.Textarea(attrs={
                "rows": 3,
                "placeholder": _("Write a message..."),
                "class": "dm-message-input",
                "autocomplete": "on",
                "autocapitalize": "sentences",
                "spellcheck": "true",
            }),
        }
