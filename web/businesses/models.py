from urllib.parse import urlencode
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _


class BusinessListing(models.Model):
    INDUSTRY_REAL_ESTATE = "real_estate"
    INDUSTRY_RESTAURANT = "restaurant"
    INDUSTRY_LAW_FIRM = "law_firm"
    INDUSTRY_DIGITAL_BUSINESS = "digital_business"
    INDUSTRY_CONSULTANT = "consultant"
    INDUSTRY_TRANSPORTATION = "transportation"
    INDUSTRY_RETAIL = "retail"
    INDUSTRY_SERVICES = "services"
    INDUSTRY_GROUPS_CLUBS = "groups_clubs"

    INDUSTRY_CHOICES = [
        (INDUSTRY_REAL_ESTATE, _("Real Estate")),
        (INDUSTRY_RESTAURANT, _("Restaurant")),
        (INDUSTRY_LAW_FIRM, _("Law Firm")),
        (INDUSTRY_DIGITAL_BUSINESS, _("Digital Business")),
        (INDUSTRY_CONSULTANT, _("Consultant")),
        (INDUSTRY_TRANSPORTATION, _("Transportation")),
        (INDUSTRY_RETAIL, _("Retail")),
        (INDUSTRY_SERVICES, _("Services")),
        (INDUSTRY_GROUPS_CLUBS, _("Groups/Clubs")),
    ]

    name = models.CharField(max_length=255)
    slug = models.SlugField(
    max_length=255,
    unique=True,
    blank=True,
    )

    industry = models.CharField(
        max_length=50,
        choices=INDUSTRY_CHOICES,
    )

    description = models.TextField(blank=True)

    hero_image = models.ImageField(
        _("Business hero image"),
        upload_to="businesses/hero_images/",
        blank=True,
        null=True,
        help_text=_("Upload a wide image that represents your business."),
    )

    address = models.CharField(
        max_length=500,
        blank=True,
        help_text="Full public street address for this business.",
    )
    city = models.CharField(max_length=120, blank=True)
    country = models.CharField(max_length=120, blank=True)

    website_url = models.URLField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    opening_hours = models.CharField(
        _("Opening hours"),
        max_length=500,
        blank=True,
        default="",
        db_default="",
    )

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="business_listings",
    )

    is_claimed = models.BooleanField(default=False)
    idbd_created = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    source_name = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
        help_text=(
            "Name of the external source that supplied this listing."
        ),
    )

    source_url = models.URLField(
        max_length=1000,
        blank=True,
        help_text="Original public source URL for this listing.",
    )

    source_external_id = models.CharField(
        max_length=255,
        blank=True,
        help_text=(
            "Business identifier assigned by the external source."
        ),
    )

    is_imported = models.BooleanField(
        default=False,
        db_index=True,
    )

    is_community = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Marks this listing as a reusable community business template."
        ),
    )

    last_imported_at = models.DateTimeField(
        blank=True,
        null=True,
    )

    discovery_hub = models.ForeignKey(
        "auctions.DiscoveryHub",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="business_listings",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Business Listing"
        verbose_name_plural = "Business Listings"
        constraints = [
            models.UniqueConstraint(
                fields=(
                    "source_name",
                    "source_external_id",
                ),
                condition=(
                    models.Q(source_name__gt="")
                    & models.Q(source_external_id__gt="")
                ),
                name="unique_business_external_source",
            ),
        ]

    @property
    def google_maps_url(self):
        if self.source_url:
            return self.source_url

        location_parts = [
            self.name,
            self.address,
            self.city,
            self.country,
        ]
        query = ", ".join(
            part.strip()
            for part in location_parts
            if part and part.strip()
        )

        if not query:
            return ""

        return "https://www.google.com/maps/search/?" + urlencode(
            {
                "api": "1",
                "query": query,
            }
        )

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or "business"
            candidate = base_slug
            number = 2

            while BusinessListing.objects.exclude(
                pk=self.pk
            ).filter(slug=candidate).exists():
                candidate = f"{base_slug}-{number}"
                number += 1

            self.slug = candidate

        super().save(*args, **kwargs)


    def __str__(self):
        return self.name



class BusinessFan(models.Model):
    business = models.ForeignKey(
        BusinessListing,
        on_delete=models.CASCADE,
        related_name="fans",
    )
    fan = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="followed_businesses",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("business", "fan")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.fan.username} is a fan of {self.business.name}"


class BusinessUpdate(models.Model):
    business = models.ForeignKey(
        BusinessListing,
        on_delete=models.CASCADE,
        related_name="updates",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="business_updates",
    )
    title = models.CharField(max_length=200)
    body = models.TextField()
    image = models.ImageField(
        upload_to="business_updates/",
        blank=True,
        null=True,
    )
    is_published = models.BooleanField(default=True)
    is_featured = models.BooleanField(
        default=False,
        help_text="Show this update at the top of the business page.",
    )

    scheduled_for = models.DateTimeField(
        blank=True,
        null=True,
        db_index=True,
        help_text="When this update becomes publicly visible.",
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.business.name}: {self.title}"


class BusinessMedia(models.Model):
    MEDIA_TYPE_IMAGE = "image"

    MEDIA_TYPE_CHOICES = [
        (MEDIA_TYPE_IMAGE, "Image"),
    ]

    business = models.ForeignKey(
        BusinessListing,
        on_delete=models.CASCADE,
        related_name="media",
    )

    media_type = models.CharField(
        max_length=20,
        choices=MEDIA_TYPE_CHOICES,
        default=MEDIA_TYPE_IMAGE,
    )

    image = models.ImageField(
        upload_to="businesses/media/",
    )

    caption = models.CharField(
        max_length=200,
        blank=True,
    )

    display_order = models.PositiveIntegerField(
        default=0,
        help_text="Lower numbers appear first.",
    )

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = [
            "display_order",
            "-created_at",
        ]
        verbose_name = "Business Media"
        verbose_name_plural = "Business Media"

    def __str__(self):
        return f"{self.business.name}: {self.caption or 'Business image'}"


class BusinessListingTransfer(models.Model):
    PENDING = "pending"
    ACCEPTED = "accepted"
    CANCELLED = "cancelled"
    DECLINED = "declined"
    STATUS_CHOICES = [
        (PENDING, _("Pending")),
        (ACCEPTED, _("Accepted")),
        (CANCELLED, _("Cancelled")),
        (DECLINED, _("Declined")),
    ]

    business = models.ForeignKey(
        BusinessListing, on_delete=models.CASCADE, related_name="transfers",
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="sent_business_transfers",
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="received_business_transfers",
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["business"],
                condition=models.Q(status="pending"),
                name="business_single_pending_transfer",
            )
        ]


class BusinessRating(models.Model):
    business = models.ForeignKey(
        BusinessListing, on_delete=models.CASCADE, related_name="ratings",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="business_ratings",
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["business", "user"], name="business_rating_one_per_user",
            ),
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name="business_rating_valid_range",
            ),
        ]


class BusinessContentTranslation(models.Model):
    business = models.ForeignKey(
        BusinessListing, null=True, blank=True, on_delete=models.CASCADE,
        related_name="content_translations",
    )
    business_update = models.ForeignKey(
        BusinessUpdate, null=True, blank=True, on_delete=models.CASCADE,
        related_name="content_translations",
    )
    event = models.ForeignKey(
        "auctions.Event", null=True, blank=True, on_delete=models.CASCADE,
        related_name="content_translations",
    )
    media = models.ForeignKey(
        BusinessMedia, null=True, blank=True, on_delete=models.CASCADE,
        related_name="content_translations",
    )
    language = models.CharField(max_length=2, choices=[("en", "English"), ("es", "Spanish"), ("pt", "Portuguese")])
    source_hash = models.CharField(max_length=64)
    source_updated_at = models.DateTimeField()
    translated_fields = models.JSONField(default=dict, blank=True)
    is_complete = models.BooleanField(default=False)
    attempt_count = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    last_error_type = models.CharField(max_length=100, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(business__isnull=False, business_update__isnull=True, event__isnull=True, media__isnull=True)
                    | models.Q(business__isnull=True, business_update__isnull=False, event__isnull=True, media__isnull=True)
                    | models.Q(business__isnull=True, business_update__isnull=True, event__isnull=False, media__isnull=True)
                    | models.Q(business__isnull=True, business_update__isnull=True, event__isnull=True, media__isnull=False)
                ),
                name="business_content_exactly_one_source",
            ),
            models.CheckConstraint(
                condition=models.Q(language__in=["en", "es", "pt"]),
                name="business_content_supported_language",
            ),
            models.UniqueConstraint(fields=["business", "language"], condition=models.Q(business__isnull=False), name="business_content_listing_lang"),
            models.UniqueConstraint(fields=["business_update", "language"], condition=models.Q(business_update__isnull=False), name="business_content_update_lang"),
            models.UniqueConstraint(fields=["event", "language"], condition=models.Q(event__isnull=False), name="business_content_event_lang"),
            models.UniqueConstraint(fields=["media", "language"], condition=models.Q(media__isnull=False), name="business_content_media_lang"),
        ]
