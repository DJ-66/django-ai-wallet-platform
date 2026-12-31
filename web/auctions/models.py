import uuid
import secrets
from datetime import timedelta
from django.conf import settings
import uuid

from django.db import models
from django.utils import timezone
from django.db import models
from django.contrib.auth.models import User
from decimal import Decimal
from django.utils.text import slugify
from django.db import transaction, models
from django.core.exceptions import ValidationError

from .validators import (
    FOUNDER_FLOOR_CREDITS,
    normalize_founder_handle,
    validate_founder_handle,
)


def platform_media_upload_path(instance, filename):
    """
    Store reusable media under the owning account.

    Generated UUID filenames prevent user-controlled paths
    and accidental filename collisions.
    """
    return (
        f"platform_media/{instance.account_id}/"
        f"{uuid.uuid4().hex}.webp"
    )


class PlatformMediaAsset(models.Model):
    """
    Reusable account-owned image inventory.

    Images are never consumed by publishing.
    Deactivation only affects future selection.
    """

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="platform_media_assets",
    )

    image = models.ImageField(
        upload_to=platform_media_upload_path,
        max_length=255,
    )

    sha256 = models.CharField(
        max_length=64,
    )

    display_order = models.PositiveIntegerField(
        default=0,
    )

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = [
            "display_order",
            "pk",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["account", "sha256"],
                name="unique_platform_media_account_hash",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.account.username} "
            f"media #{self.pk}"
        )

class NotificationSound(models.Model):
    SOUND_TYPES = [
        ("cash", "Cash / Ka-ching"),
        ("social", "Social / Tink"),
    ]

    name = models.CharField(max_length=80)
    sound_type = models.CharField(max_length=20, choices=SOUND_TYPES)
    file = models.FileField(upload_to="notification_sounds/")
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.name} ({self.sound_type})"


class DigitalItem(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to="digital_items/", blank=True, null=True)
    delivery_url = models.URLField(blank=True)

    def __str__(self):
        return self.title

class DigitalItemTranslation(models.Model):
    LANGUAGE_CHOICES = [
        ("en", "English"),
        ("es", "Spanish"),
        ("pt", "Portuguese"),
    ]

    digital_item = models.ForeignKey(
        DigitalItem,
        on_delete=models.CASCADE,
        related_name="translations",
    )

    language = models.CharField(
        max_length=10,
        choices=LANGUAGE_CHOICES,
    )

    title = models.CharField(
        max_length=200,
        blank=True,
    )

    description = models.TextField(
        blank=True,
    )

    file = models.FileField(
        upload_to="digital_item_translations/",
        blank=True,
        null=True,
    )

    delivery_url = models.URLField(
        blank=True,
    )

    class Meta:
        unique_together = (
            "digital_item",
            "language",
        )
        ordering = [
            "digital_item_id",
            "language",
        ]

    def __str__(self):
        return f"{self.digital_item.title} ({self.language})"


class Auction(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("live", "Live"),
        ("ended", "Ended"),
    ]

    title = models.CharField(max_length=200)
    digital_item = models.ForeignKey(DigitalItem, on_delete=models.PROTECT)
    hashtags = models.ManyToManyField("Hashtag", related_name="auctions", blank=True,)
    video = models.FileField(upload_to="auction_videos/", blank=True, null=True)
    image = models.ImageField(upload_to="auction_images/", blank=True, null=True)
    image_2 = models.ImageField(upload_to="auction_images/", blank=True, null=True)
    current_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    bid_increment = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    starting_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")
    reminder_60_sent = models.BooleanField(default=False)
    winner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    winner_email_sent = models.BooleanField(default=False)

    def is_live(self):
        now = timezone.now()
        return self.status == "live" and self.starts_at <= now < self.ends_at

    def active_images(self):
        return self.media.filter(
            media_type="image",
            is_active=True,
        ).order_by(
            "display_order",
            "created_at",
        )

    def hero_media(self):
        return self.active_images().first()

    def gallery_media(self):
        return self.active_images()[1:]

    def active_video(self):
        return self.media.filter(
            media_type="video",
            is_active=True,
        ).order_by(
            "display_order",
            "created_at",
        ).first()


    def __str__(self):
        return self.title

class AuctionTranslation(models.Model):
    LANGUAGE_CHOICES = [
        ("en", "English"),
        ("es", "Spanish"),
        ("pt", "Portuguese"),
    ]

    auction = models.ForeignKey(
        Auction,
        on_delete=models.CASCADE,
        related_name="translations",
    )

    language = models.CharField(
        max_length=10,
        choices=LANGUAGE_CHOICES,
    )

    title = models.CharField(
        max_length=200,
        blank=True,
    )

    description = models.TextField(
        blank=True,
    )

    hero_image = models.ImageField(
        upload_to="auction_translations/",
        blank=True,
        null=True,
    )

    use_language_hero = models.BooleanField(
        default=False,
    )

    class Meta:
        unique_together = (
            "auction",
            "language",
        )
        ordering = [
            "auction_id",
            "language",
        ]

    def __str__(self):
        return f"{self.auction.title} ({self.language})"

class AuctionMedia(models.Model):
    MEDIA_TYPE_IMAGE = "image"
    MEDIA_TYPE_VIDEO = "video"

    MEDIA_TYPE_CHOICES = [
        (MEDIA_TYPE_IMAGE, "Image"),
        (MEDIA_TYPE_VIDEO, "Video"),
    ]

    auction = models.ForeignKey(
        Auction,
        on_delete=models.CASCADE,
        related_name="media",
    )

    file = models.FileField(
        upload_to="auctions/media/",
    )

    media_type = models.CharField(
        max_length=20,
        choices=MEDIA_TYPE_CHOICES,
        default=MEDIA_TYPE_IMAGE,
        db_index=True,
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
            "created_at",
        ]
        verbose_name = "Auction Media"
        verbose_name_plural = "Auction Media"

    def make_hero(self):
        if self.media_type != self.MEDIA_TYPE_IMAGE:
            raise ValueError("Only auction images can become the hero.")

        with transaction.atomic():
            ordered_images = list(
                AuctionMedia.objects.select_for_update()
                .filter(
                    auction=self.auction,
                    media_type=self.MEDIA_TYPE_IMAGE,
                    is_active=True,
                )
                .order_by(
                    "display_order",
                    "created_at",
                    "pk",
                )
            )

            ordered_images = [
                media
                for media in ordered_images
                if media.pk != self.pk
            ]

            if not self.is_active:
                self.is_active = True

            self.display_order = 0
            self.save(
                update_fields=[
                    "display_order",
                    "is_active",
                    "updated_at",
                ]
            )

            for position, media in enumerate(
                ordered_images,
                start=1,
            ):
                if media.display_order != position:
                    AuctionMedia.objects.filter(
                        pk=media.pk,
                    ).update(
                        display_order=position,
                    )


    def __str__(self):
        return (
            f"Auction {self.auction_id}: "
            f"{self.get_media_type_display()} "
            f"#{self.display_order + 1}"
        )


class Bid(models.Model):
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="bids")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)


class BidWallet(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    credits = models.PositiveIntegerField(default=0)

    pay_code = models.CharField(max_length=12, unique=True, blank=True, null=True)
    wallet_code = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    signup_bonus_given = models.BooleanField(default=False)

    referral_code = models.CharField(max_length=12, unique=True, blank=True, null=True)
    referred_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="referred_users"
    )

    pending_referral_business = models.ForeignKey(
        "businesses.BusinessListing",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pending_referral_wallets",
    )

    referral_bonus_given = models.BooleanField(default=False)

    source_node = models.ForeignKey(
        "NodeProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="referred_wallets"
)

    def __str__(self):
        return f"{self.user} ({self.credits} credits)"

class WalletTransaction(models.Model):
    TRANSACTION_TYPES = [
        ("transfer", "Transfer"),
        ("tip", "Tip"),
        ("unlock", "Premium Unlock"),
        ("purchase", "Purchase"),
        ("credit_purchase", "Credit Purchase"),
        ("commission", "Commission"),
        ("bonus", "Bonus"),
        ("game", "Game"),
        ("ai_message", "AI Message"),
        ("autopost_subscription", "AutoPost Subscription"),
        ("autopost_publication", "AutoPost Publication"),
]

    sender = models.ForeignKey(
        "BidWallet",
        null=True,
        blank=True,
        related_name="sent_transactions",
        on_delete=models.SET_NULL
    )

    receiver = models.ForeignKey(
        "BidWallet",
        null=True,
        blank=True,
        related_name="received_transactions",
        on_delete=models.SET_NULL
    )

    amount = models.DecimalField(max_digits=12, decimal_places=2)

    transaction_type = models.CharField(
        max_length=32,
        choices=TRANSACTION_TYPES
    )

    reference = models.CharField(max_length=255, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.sender} → {self.receiver} ({self.amount})"


class NodeProfile(models.Model):
    ROLE_CHOICES = [
        ("affiliate", "Affiliate Host"),
        ("sales", "Sales Node Operator"),
        ("validator", "Validator Node Operator"),
    ]

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("active", "Active"),
        ("suspended", "Suspended"),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="affiliate")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")

    node_name = models.CharField(max_length=120, blank=True)
    node_slug = models.SlugField(max_length=80, unique=True, blank=True, null=True)
    node_domain = models.CharField(max_length=255, blank=True)

    api_key = models.CharField(max_length=64, unique=True, blank=True, null=True)
    validator_public_key = models.TextField(blank=True)

    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)

    created_at = models.DateTimeField(auto_now_add=True)

    def is_affiliate(self):
        return self.role == "affiliate"

    def can_sell_credits(self):
        return self.role in ["sales", "validator"] and self.status == "active"

    def can_validate(self):
        return self.role == "validator" and self.status == "active"

    def __str__(self):
        return f"{self.user.username} - {self.get_role_display()}"

    def generate_api_key():
        return secrets.token_urlsafe(32)


class CreditPackage(models.Model):
    name = models.CharField(max_length=100)

    credits = models.PositiveIntegerField(
        help_text="Number of credits the user receives"
    )

    price_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Price in USD (used for commission calculations)"
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} - {self.credits} credits (${self.price_usd})"


class CreditPurchase(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    wallet = models.ForeignKey("BidWallet", on_delete=models.CASCADE)

    package = models.ForeignKey("CreditPackage", on_delete=models.PROTECT)

    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)

    external_id = models.CharField(
        max_length=255,
        unique=True,
        help_text="Idempotency key (Stripe payment ID, crypto tx hash, etc)"
    )

    source_type = models.CharField(
        max_length=20,
        choices=[
            ("direct", "Direct"),
            ("referral", "Referral"),
            ("node", "Node"),
        ],
        default="direct"
    )

    source_node = models.ForeignKey(
        "NodeProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} - {self.package} - ${self.amount_paid}"



class VendingProduct(models.Model):
    MODE_PAY = "pay"
    MODE_SPEND = "spend"
    MODE_HOLD = "hold"

    MODE_CHOICES = [
        (MODE_PAY, "Pay"),
        (MODE_SPEND, "Spend"),
        (MODE_HOLD, "Hold"),
    ]

    SETTLEMENT_PLATFORM = "platform"
    SETTLEMENT_DIRECT_SELLER = "direct_seller"

    SETTLEMENT_MODE_CHOICES = [
        (
            SETTLEMENT_PLATFORM,
            "FANZ Platform",
        ),
        (
            SETTLEMENT_DIRECT_SELLER,
            "Direct Seller",
        ),
    ]

    product_key = models.SlugField(
        max_length=100,
        unique=True,
    )

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="vending_products",
    )

    display_name = models.CharField(
        max_length=160,
    )

    description = models.TextField(
        blank=True,
        default="",
    )

    mode = models.CharField(
        max_length=16,
        choices=MODE_CHOICES,
        default=MODE_PAY,
    )

    settlement_mode = models.CharField(
        max_length=24,
        choices=SETTLEMENT_MODE_CHOICES,
        default=SETTLEMENT_PLATFORM,
    )

    price_usd = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )

    fulfillment_type = models.CharField(
        max_length=64,
    )

    fulfillment_metadata = models.JSONField(
        default=dict,
        blank=True,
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

    def __str__(self):
        return (
            f"{self.display_name} "
            f"({self.product_key})"
        )


class PaymentIntent(models.Model):
    SETTLEMENT_BTCPAY = "btcpay"
    SETTLEMENT_SUI = "sui"
    SETTLEMENT_INTERNAL = "internal"

    SETTLEMENT_SOURCE_CHOICES = [
        (SETTLEMENT_BTCPAY, "BTCPay"),
        (SETTLEMENT_SUI, "Sui"),
        (SETTLEMENT_INTERNAL, "Internal"),
    ]

    PURPOSE_CHOICES = [
        ("integration_test", "Integration Test"),
        ("credit_purchase", "Credit Purchase"),
        ("donation", "Donation"),
        ("founder_purchase", "Founder Purchase"),
        ("platform_service", "Platform Service"),
        ("economy_asset_purchase", "Economy Asset Purchase"),
    ]

    STATUS_CHOICES = [
        ("created", "Created"),
        ("invoice_created", "Invoice Created"),
        ("processing", "Processing"),
        ("settled", "Settled"),
        ("expired", "Expired"),
        ("invalid", "Invalid"),
        ("fulfilled", "Fulfilled"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="payment_intents",
    )

    purpose = models.CharField(
        max_length=32,
        choices=PURPOSE_CHOICES,
    )

    vending_product = models.ForeignKey(
        "VendingProduct",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="payment_intents",
    )

    status = models.CharField(
        max_length=32,
        choices=STATUS_CHOICES,
        default="created",
    )

    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )

    currency = models.CharField(
        max_length=10,
        default="USD",
    )

    settlement_source = models.CharField(
        max_length=16,
        choices=SETTLEMENT_SOURCE_CHOICES,
        default=SETTLEMENT_BTCPAY,
    )

    settlement_reference = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    btcpay_invoice_id = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )

    btcpay_checkout_link = models.URLField(
        max_length=500,
        blank=True,
    )

    credit_package = models.ForeignKey(
        "CreditPackage",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="payment_intents",
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    fulfilled_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return (
            f"{self.purpose} - {self.amount} {self.currency} "
            f"- {self.status}"
        )


EVENT_TYPES = [
    ("general", "General"),
    ("promotion", "Promotion"),
    ("music", "Live Music"),
    ("food", "Food"),
    ("community", "Community"),
    ("private", "Private"),
    ("holiday", "Holiday"),
]


class Event(models.Model):
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="created_events",
    )
    business = models.ForeignKey(
        "businesses.BusinessListing",
        on_delete=models.SET_NULL,
        related_name="events",
        blank=True,
        null=True,
    )
    event_type = models.CharField(
        max_length=20,
        choices=EVENT_TYPES,
        default="general",
    )

    title = models.CharField(max_length=200)
    description = models.TextField()
    start_at = models.DateTimeField()
    end_at = models.DateTimeField(
        blank=True,
        null=True,
    )
    recurrence_frequency = models.CharField(
        max_length=10,
        choices=[
            ("once", "One time"),
            ("daily", "Daily"),
            ("weekly", "Weekly"),
            ("monthly", "Monthly"),
        ],
        default="once",
        db_default="once",
    )

    recurrence_weekdays = models.JSONField(
        default=list, blank=True,
        db_default=models.Value([], output_field=models.JSONField()),
    )

    recurrence_until = models.DateField(
        null=True, blank=True,
    )

    recurrence_timezone = models.CharField(
        max_length=64,
        default="America/Asuncion",
        db_default="America/Asuncion",
    )

    recurrence_skipped_dates = models.JSONField(
        default=list, blank=True,
        db_default=models.Value([], output_field=models.JSONField()),
    )

    discussion_enabled = models.BooleanField(
        default=True,
        db_default=True,
    )

    location = models.CharField(
        max_length=255,
        blank=True,
    )
    image = models.ImageField(
        upload_to="events/",
        blank=True,
        null=True,
    )
    is_published = models.BooleanField(default=True)
    is_cancelled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_at"]

    def next_scheduled_occurrence(self, now=None):
        from datetime import date
        from .event_recurrence import next_occurrence

        return next_occurrence(
            start_at=self.start_at,
            end_at=self.end_at,
            now=now or timezone.now(),
            frequency=self.recurrence_frequency,
            weekdays=self.recurrence_weekdays,
            until=self.recurrence_until,
            timezone_name=self.recurrence_timezone,
            skipped_dates=[
                date.fromisoformat(value)
                for value in self.recurrence_skipped_dates
            ],
        )

    @property
    def display_start_at(self):
        occurrence = self.next_scheduled_occurrence()

        return (
            occurrence.start_at
            if occurrence else self.start_at
        )

    @property
    def display_end_at(self):
        occurrence = self.next_scheduled_occurrence()

        return (
            occurrence.end_at
            if occurrence else self.end_at
        )

    @property
    def occurrence_status(self):
        now = timezone.now()
        occurrence = self.next_scheduled_occurrence(now)

        if occurrence is None:
            return "ended"

        if occurrence.is_active(now):
            return "active"

        return "upcoming"

    def __str__(self):
        return self.title



class EventComment(models.Model):
    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="comments",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="event_comments",
    )

    parent = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        related_name="replies",
        null=True,
        blank=True,
    )

    content = models.TextField(max_length=1000)

    created_at = models.DateTimeField(auto_now_add=True)

    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"Event comment {self.pk} on event {self.event_id}"


class AICompanion(models.Model):
    PROVIDER_CHOICES = [
        ("local_ollama", "Local Ollama"),
        ("local_deepseek", "Local DeepSeek"),
        ("openai", "OpenAI Deluxe"),
    ]

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_companions",
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    provider = models.CharField(max_length=30, choices=PROVIDER_CHOICES, default="local_deepseek")

    prompt_key = models.CharField(
        max_length=50,
        default="flirty_social",
    )

    system_prompt = models.TextField()
    cost_per_message = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    is_deluxe = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


    def __str__(self):
        return self.name


class AIConversation(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    companion = models.ForeignKey("AICompanion", on_delete=models.CASCADE)
    is_pinned = models.BooleanField(default=False)
    title = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} → {self.companion.name}"


class AIMessage(models.Model):
    ROLE_CHOICES = [
        ("user", "User"),
        ("assistant", "Assistant"),
        ("system", "System"),
    ]

    conversation = models.ForeignKey(
        "AIConversation",
        on_delete=models.CASCADE,
        related_name="messages"
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    content = models.TextField()
    credits_charged = models.PositiveIntegerField(default=0)
    provider_used = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.role}: {self.content[:40]}"


class AICreatorMemory(models.Model):
    creator = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="ai_creator_memories"
    )
    fan = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="ai_fan_memories"
    )

    fan_status = models.BooleanField(default=False)

    total_tips = models.PositiveIntegerField(default=0)
    total_unlocks = models.PositiveIntegerField(default=0)
    total_tip_credits = models.PositiveIntegerField(default=0)
    total_unlock_credits = models.PositiveIntegerField(default=0)

    first_contact_date = models.DateTimeField(auto_now_add=True)
    last_contact_date = models.DateTimeField(auto_now=True)

    conversation_count = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("creator", "fan")
        ordering = ["-last_contact_date"]

    def __str__(self):
        return f"{self.fan.username} → {self.creator.username}"

    @property
    def relationship_score(self):
        score = 0
        score += self.total_tips * 3
        score += self.total_unlocks * 5
        score += self.conversation_count

        if self.fan_status:
            score += 10

        return score

    @property
    def relationship_tier(self):
        score = self.relationship_score

        if score >= 100:
            return "Super Fan"
        if score >= 50:
            return "VIP"
        if score >= 25:
            return "Supporter"
        if score >= 10:
            return "Fan"

        return "Visitor"

class AIFanMemoryNote(models.Model):
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_fan_memory_notes_created",
    )

    fan = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_fan_memory_notes",
    )

    note = models.CharField(max_length=255)

    source = models.CharField(
        max_length=50,
        blank=True,
        default="manual",
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.creator} remembers {self.fan}: {self.note}"


class FavoriteAuction(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="favorite_auctions",
    )
    auction = models.ForeignKey(
        Auction,
        on_delete=models.CASCADE,
        related_name="favorites",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "auction")

class UserProfile(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="profile"
    )

    display_name = models.CharField(max_length=80, blank=True)
    bio = models.TextField(blank=True)
    is_ai_creator = models.BooleanField(default=False)

    avatar = models.ImageField(
        upload_to="avatars/",
        blank=True,
        null=True
    )

    is_ai_influencer = models.BooleanField(
        default=False,
        help_text="Display the AI Influencer badge on the public profile."
    )

    
    banner = models.ImageField(
        upload_to="profile_banners/",
        blank=True,
        null=True
    )


    bank_qr_image = models.ImageField(
        upload_to="payment_qr/",
        blank=True,
        null=True
    )

    payment_card_title = models.CharField(
        max_length=60,
        blank=True,
        default="",
    )

    payment_card_subtitle = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    bank_payment_notes = models.TextField(
        blank=True
    )
    

    payment_title_preset = models.ForeignKey(
        "PaymentQRPreset",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    payment_subtitle_preset = models.ForeignKey(
        "PaymentQRPreset",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    payment_message_preset = models.ForeignKey(
        "PaymentQRPreset",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    location = models.CharField(max_length=120, blank=True)

    sui_address = models.CharField(
        max_length=66,
        blank=True,
        default="",
        help_text=(
            "Optional public Sui wallet address used for "
            "Sui tips, donations, custom meme coins, "
            "and @4char vending."
        ),
    )

    website = models.URLField(blank=True)
    youtube = models.URLField(blank=True)
    instagram = models.URLField(blank=True)
    x_url = models.URLField(blank=True)
    tiktok = models.URLField(blank=True)
    telegram = models.URLField(blank=True)
    whatsapp = models.CharField(max_length=255, blank=True)

    featured_link_1_label = models.CharField(max_length=80, blank=True)
    featured_link_1_url = models.URLField(blank=True)

    featured_link_2_label = models.CharField(max_length=80, blank=True)
    featured_link_2_url = models.URLField(blank=True)

    featured_link_3_label = models.CharField(max_length=80, blank=True)
    featured_link_3_url = models.URLField(blank=True) 



    email_notifications_enabled = models.BooleanField(
        default=True,
        help_text="Receive optional FANZ email notifications.",
    )

    fan_count = models.PositiveIntegerField(default=0)

    is_verified = models.BooleanField(default=False)
    is_official = models.BooleanField(default=False)
    is_platform_account = models.BooleanField(
        default=False,
        help_text="FANZ Platform Account.",
    )
    is_ai_creator = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


    @property
    def whatsapp_url(self):
        from .profile_whatsapp import whatsapp_profile_url

        return whatsapp_profile_url(self.whatsapp)

    def __str__(self):
        return self.display_name or self.user.username


class UserProfileLocalizationState(models.Model):
    """Persistent retry state for public profile localization."""

    profile = models.OneToOneField(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="localization_state",
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    source_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    last_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return (
            f"Profile localization {self.profile_id} "
            f"(failures={self.attempt_count})"
        )


class UserProfileTranslation(models.Model):
    LANGUAGE_CHOICES = [
        ("en", "English"),
        ("es", "Spanish"),
        ("pt", "Portuguese"),
    ]

    profile = models.ForeignKey(
        UserProfile,
        on_delete=models.CASCADE,
        related_name="translations",
    )

    language = models.CharField(
        max_length=2,
        choices=LANGUAGE_CHOICES,
    )

    display_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    bio = models.TextField(
        blank=True,
    )

    payment_card_title = models.CharField(
        max_length=60,
        blank=True,
        default="",
    )

    payment_card_subtitle = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    bank_payment_notes = models.TextField(
        blank=True,
    )

    ai_source_fingerprints = models.JSONField(
        default=dict,
        blank=True,
        editable=False,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "language"],
                name="unique_user_profile_translation_language",
            ),
        ]

    def __str__(self):
        return f"{self.profile} [{self.language}]"

class Hashtag(models.Model):
    name = models.CharField(max_length=50, unique=True)
    usage_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"#{self.name}"

class ActiveFeedPostManager(models.Manager):
    """Exclude soft-deleted posts from normal application access."""

    def get_queryset(self):
        return super().get_queryset().filter(
            deleted_at__isnull=True,
        )


class FeedPost(models.Model):
    objects = ActiveFeedPostManager()
    all_objects = models.Manager()

    user = models.ForeignKey(User, on_delete=models.CASCADE)

    title = models.CharField(
        max_length=120,
        blank=True,
        default=""
    )

    content = models.TextField(max_length=2500)

    hashtags = models.ManyToManyField(
        "Hashtag",
        blank=True,
        related_name="posts"
    )

    image = models.ImageField(
        upload_to="feed/",
        blank=True,
        null=True
    )
    
    is_pinned = models.BooleanField(default=False)

    is_public = models.BooleanField(default=True)
    profile_only = models.BooleanField(
        default=False,
        db_default=False,
    )

    # 🔒 Paid / locked posts
    is_paid = models.BooleanField(default=False)

    unlock_price = models.PositiveIntegerField(
        default=0
    )

    created_at = models.DateTimeField(auto_now_add=True)

    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]
        default_manager_name = "objects"
        base_manager_name = "all_objects"

    def __str__(self):
        return f"{self.user.username}: {self.content[:40]}"


class FeedPostTranslation(models.Model):
    LANGUAGE_CHOICES = [
        ("en", "English"),
        ("es", "Spanish"),
        ("pt", "Portuguese"),
    ]

    post = models.ForeignKey(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="translations",
    )

    language = models.CharField(
        max_length=2,
        choices=LANGUAGE_CHOICES,
    )

    title = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    content = models.TextField(
        max_length=2500,
        blank=True,
        default="",
    )

    image = models.ImageField(
        upload_to="feed/translations/",
        blank=True,
        null=True,
        help_text=(
            "Optional cover image for this language. "
            "Falls back to the original post image."
        ),
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["post", "language"],
                name="unique_feed_post_translation_language",
            ),
        ]

    def __str__(self):
        return f"{self.post_id} [{self.language}]"

class FeedPostMedia(models.Model):
    MEDIA_TYPE_IMAGE = "image"
    MEDIA_TYPE_VIDEO = "video"
    MEDIA_TYPE_AUDIO = "audio"
    MEDIA_TYPE_PDF = "pdf"

    MEDIA_TYPE_CHOICES = [
        (MEDIA_TYPE_IMAGE, "Image"),
        (MEDIA_TYPE_VIDEO, "Video"),
        (MEDIA_TYPE_AUDIO, "Audio"),
        (MEDIA_TYPE_PDF, "PDF"),
    ]

    post = models.ForeignKey(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="media",
    )

    file = models.FileField(
        upload_to="feed/media/",
    )

    media_type = models.CharField(
        max_length=20,
        choices=MEDIA_TYPE_CHOICES,
        default=MEDIA_TYPE_IMAGE,
        db_index=True,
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
            "created_at",
        ]
        verbose_name = "Feed Post Media"
        verbose_name_plural = "Feed Post Media"

    def __str__(self):
        return (
            f"Post {self.post_id}: "
            f"{self.caption or self.get_media_type_display()}"
        )

class PostUnlock(models.Model):
    post = models.ForeignKey(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="unlocks"
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    price_paid = models.PositiveIntegerField()
    unlocked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("post", "user")

    def __str__(self):
        return f"{self.user.username} unlocked post {self.post_id}"

class PostLike(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)


    post = models.ForeignKey(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="likes"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "post")

    def __str__(self):
        return f"{self.user.username} likes {self.post.id}"

class PostComment(models.Model):
    post = models.ForeignKey(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="comments"
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="replies"
    )
    content = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Comment by {self.user.username} on post {self.post_id}"


class Fan(models.Model):
    creator = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="fans"
    )
    fan = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="fanning"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("creator", "fan")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.fan.username} is a fan of {self.creator.username}"


class Notification(models.Model):

    FAN = "fan"
    TIP = "tip"
    UNLOCK = "unlock"
    AUCTION = "auction"
    LIKE = "like"
    COMMENT = "comment"
    MESSAGE = "message"

    TYPE_CHOICES = [
        (FAN, "Fan"),
        (TIP, "Tip"),
        (UNLOCK, "Unlock"),
        (AUCTION, "Auction"),
        (LIKE, "Like"),
        (COMMENT, "Comment"),
        (MESSAGE, "Message"),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="notifications"
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notification_actions"
    )
    notification_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default=FAN,
    )
    message = models.CharField(max_length=255)
    metadata = models.JSONField(default=dict, blank=True)
    count = models.PositiveIntegerField(default=1)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-created_at"]

    def __str__(self):
        return f"Notification for {self.user.username}: {self.message}"


class Conversation(models.Model):
    participants = models.ManyToManyField(
        User,
        related_name="conversations"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_message_at"]

    def __str__(self):
        return f"Conversation {self.id}"


class DirectMessage(models.Model):
    HUMAN = "human"
    AI = "ai"
    SYSTEM = "system"

    MESSAGE_TYPE_CHOICES = [
        (HUMAN, "Human"),
        (AI, "AI"),
        (SYSTEM, "System"),
    ]

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages"
    )
    sender = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="sent_direct_messages"
    )
    body = models.TextField(max_length=2000)
    original_language = models.CharField(
        max_length=5,
        blank=True,
        default="",
    )
    translations = models.JSONField(
        default=dict,
        blank=True,
    )
    message_type = models.CharField(
        max_length=10,
        choices=MESSAGE_TYPE_CHOICES,
        default=HUMAN,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)
    generated_by_ai = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Message from {self.sender.username} in conversation {self.conversation_id}"



class DiscoveryHub(models.Model):
    hashtag = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    title = models.CharField(max_length=160)
    subtitle = models.TextField(blank=True)
    hero_image = models.ImageField(upload_to="discovery_hubs/", blank=True, null=True)
    button_text = models.CharField(max_length=80, blank=True)
    button_url = models.URLField(blank=True)
    telegram_text = models.TextField(blank=True)
    pinterest_text = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.hashtag)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ["sort_order", "title"]

    def get_translation(self, language="en"):
        """
        Return the best available translation for this hub.

        Fallback order:
            requested language
            Spanish (for Guaraní)
            English
        """

        fallback_order = [language]

        if language == "gn":
            fallback_order.append("es")

        if "en" not in fallback_order:
            fallback_order.append("en")

        for code in fallback_order:
            translation = (
                self.translations
                .filter(language=code, is_active=True)
                .first()
            )

            if translation:
                return translation

        return None

    def __str__(self):
        return self.title


class DiscoveryHubTranslation(models.Model):
    LANGUAGE_CHOICES = [
        ("en", "English"),
        ("es", "Spanish"),
        ("pt", "Portuguese"),
    ]

    hub = models.ForeignKey(
        DiscoveryHub,
        on_delete=models.CASCADE,
        related_name="translations"
    )

    language = models.CharField(
        max_length=10,
        choices=LANGUAGE_CHOICES
    )

    title = models.CharField(max_length=200)
    subtitle = models.TextField(blank=True)

    hero_image = models.ImageField(
        upload_to="discovery_hubs/",
        blank=True,
        null=True
    )

    button_text = models.CharField(max_length=100, blank=True)
    button_url = models.CharField(max_length=255, blank=True)

    telegram_text = models.TextField(blank=True)
    pinterest_text = models.TextField(blank=True)

    seo_title = models.CharField(max_length=200, blank=True)
    seo_description = models.TextField(blank=True)

    template_name = models.CharField(
        max_length=100,
        blank=True,
        default="default",
        help_text="Template key for this localized Discovery Experience, e.g. default, restaurants, hotels, doctors."
    )
    
    system_prompt = models.TextField(blank=True)
    ai_personality = models.CharField(max_length=100, blank=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("hub", "language")
        ordering = ["hub__sort_order", "language"]

    def __str__(self):
        return f"{self.hub.title} ({self.language})"

class FounderAccount(models.Model):
    """
    Permanent scarce FANZ Founder property representing one valid
    canonical 1-4 character handle.

    The property exists independently of whether a Django User
    currently occupies/operates it.
    """

    STATUS_AVAILABLE = "available"
    STATUS_OWNED = "owned"
    STATUS_LISTED = "listed"
    STATUS_RESERVED = "reserved"
    STATUS_TREASURY = "treasury"

    STATUS_CHOICES = [
        (STATUS_AVAILABLE, "Available"),
        (STATUS_OWNED, "Owned"),
        (STATUS_LISTED, "Listed"),
        (STATUS_RESERVED, "Reserved"),
        (STATUS_TREASURY, "FANZ Treasury"),
    ]

    handle = models.CharField(
        max_length=4,
        unique=True,
    )

    handle_length = models.PositiveSmallIntegerField(
        blank=True,
    )

    current_account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="founder_account",
    )
    owner_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="owned_founder_accounts",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_AVAILABLE,
    )

    floor_price_credits = models.PositiveIntegerField(
        default=FOUNDER_FLOOR_CREDITS,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["handle_length", "handle"]

    def clean(self):
        super().clean()

        self.handle = validate_founder_handle(self.handle)
        self.handle_length = len(self.handle)

        if self.floor_price_credits < FOUNDER_FLOOR_CREDITS:
            raise ValidationError(
                f"Founder Accounts cannot have a floor price below "
                f"{FOUNDER_FLOOR_CREDITS} credits."
            )


    def save(self, *args, **kwargs):
        self.handle = normalize_founder_handle(self.handle)
        self.handle_length = len(self.handle)

        validate_founder_handle(self.handle)

        if self.floor_price_credits < FOUNDER_FLOOR_CREDITS:
            raise ValueError(
                f"Founder Accounts cannot have a floor price below "
                f"{FOUNDER_FLOOR_CREDITS} credits."
            )

        super().save(*args, **kwargs)


    def __str__(self):
        return f"@{self.handle} (Founder)"


class AccountControl(models.Model):
    """
    Authoritative FANZ account-control edge.

    A controlled account may have at most one direct controller.
    Root accounts have no AccountControl row as controlled_account.

    Cycle prevention and authoritative-root resolution belong in the
    Founder ownership service layer, not recursive User model fields.
    """

    controller_account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="controlled_account_edges",
    )

    controlled_account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="controller_edge",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(
                    controller_account=models.F("controlled_account")
                ),
                name="account_control_no_direct_self_control",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.controller_account.username} controls "
            f"@{self.controlled_account.username}"
        )

class FounderOwnershipLedger(models.Model):
    """
    Append-only authoritative ownership provenance for Founder property.

    Records are hash-chained globally in sequence order.
    Creation must go through the Founder ledger service.
    """

    TRANSFER_P2P_FIXED = "p2p_fixed"
    TRANSFER_P2P_BLIND = "p2p_blind"
    TRANSFER_MINIMUM_CONVEYANCE = "minimum_conveyance"
    TRANSFER_TREASURY_RELEASE = "treasury_release"
    TRANSFER_CB_REDEMPTION = "cb_redemption"
    TRANSFER_GIFT_CLAIM = "gift_claim"

    TRANSFER_TYPE_CHOICES = [
        (TRANSFER_P2P_FIXED, "P2P Fixed Price"),
        (TRANSFER_P2P_BLIND, "P2P Blind Sale"),
        (
            TRANSFER_MINIMUM_CONVEYANCE,
            "Minimum Founder Conveyance",
        ),
        (
            TRANSFER_TREASURY_RELEASE,
            "FANZ Treasury Release",
        ),
        (
            TRANSFER_CB_REDEMPTION,
            "FANZ CB Redemption",
        ),
        (
            TRANSFER_GIFT_CLAIM,
            "Founder Gift Claim",
        ),
    ]

    sequence = models.PositiveBigIntegerField(
        unique=True,
        editable=False,
    )

    founder_account = models.ForeignKey(
        FounderAccount,
        on_delete=models.PROTECT,
        related_name="ownership_ledger",
    )

    handle_snapshot = models.CharField(
        max_length=4,
        editable=False,
    )

    seller_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_ledger_sales",
    )

    buyer_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_ledger_purchases",
    )

    transfer_type = models.CharField(
        max_length=32,
        choices=TRANSFER_TYPE_CHOICES,
        default=TRANSFER_MINIMUM_CONVEYANCE,
    )

    sale_price_credits = models.PositiveBigIntegerField()

    platform_fee_credits = models.PositiveBigIntegerField()

    seller_proceeds_credits = models.PositiveBigIntegerField()

    wallet_transaction_ids = models.JSONField(
        default=list,
        blank=True,
    )

    previous_hash = models.CharField(
        max_length=64,
        editable=False,
    )

    record_hash = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
    )

    metadata_snapshot = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        transfer_type="gift_claim",
                        sale_price_credits=0,
                        platform_fee_credits=0,
                        seller_proceeds_credits=0,
                    )
                    |
                    models.Q(
                        sale_price_credits__gte=FOUNDER_FLOOR_CREDITS
                    )
                ),
                name="founder_ledger_valid_conveyance_value",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    sale_price_credits=(
                        models.F("platform_fee_credits")
                        + models.F("seller_proceeds_credits")
                    )
                ),
                name="founder_ledger_settlement_balances",
            ),
        ]

    def __str__(self):
        return (
            f"Founder ledger #{self.sequence}: "
            f"@{self.handle_snapshot}"
        )


class FounderLedgerHead(models.Model):
    """
    Singleton serialization point for the Founder hash chain.

    The row is locked with SELECT ... FOR UPDATE whenever a new
    ownership ledger record is appended.
    """

    key = models.CharField(
        max_length=32,
        unique=True,
        default="founder",
        editable=False,
    )

    last_sequence = models.PositiveBigIntegerField(
        default=0,
        editable=False,
    )

    last_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return (
            f"Founder Ledger Head "
            f"#{self.last_sequence}"
        )

class FounderListing(models.Model):
    """
    Marketplace listing for one transferable Founder property.

    A Founder property may have at most one active listing.
    One owner/root may list unlimited different Founder properties.
    """

    SOURCE_P2P = "p2p"
    SOURCE_TIENDA = "tienda"

    SOURCE_CHOICES = [
    (SOURCE_P2P, "P2P Marketplace"),
    (SOURCE_TIENDA, "Founder Tienda"),
    ]

    TIENDA_FIXED = "fixed"
    TIENDA_BLIND = "blind"
    TIENDA_SWAMP = "swamp"

    TIENDA_LANE_CHOICES = [
    (TIENDA_FIXED, "Fixed Price"),
    (TIENDA_BLIND, "Blind Offer"),
    (TIENDA_SWAMP, "Swamp Land"),
]
    SALE_FIXED = "fixed"
    SALE_BLIND = "blind"

    SALE_TYPE_CHOICES = [
        (SALE_FIXED, "Fixed Price"),
        (SALE_BLIND, "Blind Sale"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_SOLD = "sold"
    STATUS_EXPIRED = "expired"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_SOLD, "Sold"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    founder_account = models.ForeignKey(
        FounderAccount,
        on_delete=models.PROTECT,
        related_name="listings",
    )

    seller_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_listings",
    )

    listing_source = models.CharField(
        max_length=16,
        choices=SOURCE_CHOICES,
        default=SOURCE_P2P,
    )

    tienda_lane = models.CharField(
        max_length=16,
        choices=TIENDA_LANE_CHOICES,
        null=True,
        blank=True,
    )


    sale_type = models.CharField(
        max_length=16,
        choices=SALE_TYPE_CHOICES,
    )

    fixed_price_credits = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    include_creator_coin_balance = models.BooleanField(
        default=False,
    )

    creator_coin_amount_base_units = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    creator_coin_type_snapshot = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    creator_coin_name_snapshot = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    creator_coin_symbol_snapshot = models.CharField(
        max_length=32,
        blank=True,
        default="",
    )

    creator_coin_seller_address = models.CharField(
        max_length=66,
        blank=True,
        default="",
    )

    minimum_bid_credits = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    starts_at = models.DateTimeField(
        default=timezone.now,
    )

    ends_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["founder_account"],
                condition=models.Q(status="active"),
                name="unique_active_founder_listing_per_asset",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        sale_type="fixed",
                        fixed_price_credits__gte=FOUNDER_FLOOR_CREDITS,
                    )
                    |
                    models.Q(
                        sale_type="blind",
                        minimum_bid_credits__gte=FOUNDER_FLOOR_CREDITS,
                    )
                ),
                name="founder_listing_minimum_200_credits",
            ),

            models.CheckConstraint(
                condition=(
                models.Q(
                    listing_source="p2p",
                    tienda_lane__isnull=True,
                )
                |
                models.Q(
                    listing_source="tienda",
                    tienda_lane__isnull=False,
        )
    ),
            name="founder_listing_tienda_lane_matches_source",
),

            models.CheckConstraint(
                condition=(
                    ~models.Q(tienda_lane="swamp")
                    |
                    models.Q(
                        sale_type="fixed",
                        fixed_price_credits=FOUNDER_FLOOR_CREDITS,
                    )
                ),
                name="founder_tienda_swamp_exactly_200_fixed",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.founder_account.handle} "
            f"{self.get_sale_type_display()} "
            f"[{self.status}]"
        )


class FounderBid(models.Model):
    """
    One funded bid on a blind Founder listing.

    Each bidder/root has at most one current bid per listing.
    Raising a bid updates that economic position through the service layer.
    """

    STATUS_ACTIVE = "active"
    STATUS_OUTBID = "outbid"
    STATUS_WON = "won"
    STATUS_LOST = "lost"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_OUTBID, "Outbid"),
        (STATUS_WON, "Won"),
        (STATUS_LOST, "Lost"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    listing = models.ForeignKey(
        FounderListing,
        on_delete=models.PROTECT,
        related_name="bids",
    )

    bidder_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_bids",
    )

    amount_credits = models.PositiveBigIntegerField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = [
            "-amount_credits",
            "created_at",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "listing",
                    "bidder_root",
                ],
                condition=models.Q(status="active"),
                name="unique_active_founder_bid_per_root_listing",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    amount_credits__gte=FOUNDER_FLOOR_CREDITS
                ),
                name="founder_bid_minimum_200_credits",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.bidder_root.username} bid "
            f"{self.amount_credits} cr on "
            f"@{self.listing.founder_account.handle}"
        )


class FounderCreditHold(models.Model):
    """
    Credits reserved for one funded Founder bid.

    Held credits have already been removed from the bidder's spendable
    BidWallet balance. They are either released back or consumed at
    settlement.
    """

    STATUS_HELD = "held"
    STATUS_RELEASED = "released"
    STATUS_CONSUMED = "consumed"

    STATUS_CHOICES = [
        (STATUS_HELD, "Held"),
        (STATUS_RELEASED, "Released"),
        (STATUS_CONSUMED, "Consumed"),
    ]

    bid = models.OneToOneField(
        FounderBid,
        on_delete=models.PROTECT,
        related_name="credit_hold",
    )

    wallet = models.ForeignKey(
        BidWallet,
        on_delete=models.PROTECT,
        related_name="founder_credit_holds",
    )

    amount_credits = models.PositiveBigIntegerField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_HELD,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    amount_credits__gte=FOUNDER_FLOOR_CREDITS
                ),
                name="founder_credit_hold_minimum_200_credits",
            ),
        ]

    def __str__(self):
        return (
            f"{self.amount_credits} cr held for "
            f"Founder bid #{self.bid_id}"
        )
#end


class EconomyAsset(models.Model):
    """
    Optional creator/community economy attached to a scarce FANZ Founder property.

    FANZ records the asset definition and on-chain identity here. External
    blockchain ownership remains authoritative for distributed coins.
    """

    STATUS_DRAFT = "draft"
    STATUS_ACTIVE = "active"
    STATUS_DISABLED = "disabled"

    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_DISABLED, "Disabled"),
    ]

    founder_account = models.OneToOneField(
        FounderAccount,
        on_delete=models.PROTECT,
        related_name="economy_asset",
        null=True,
        blank=True,
    )

    name = models.CharField(
        max_length=64,
        unique=True,
    )

    symbol = models.CharField(
        max_length=16,
        unique=True,
    )

    chain = models.CharField(
        max_length=16,
        default="sui",
    )

    # Canonical on-chain type, e.g. package::module::COIN_TYPE.
    coin_type = models.CharField(
        max_length=512,
        unique=True,
        null=True,
        blank=True,
    )

    # Sui Coin/Currency amounts use base units.
    decimals = models.PositiveSmallIntegerField(
        default=6,
    )

    # 21,000,000,000 coins with 6 decimals.
    genesis_supply_base_units = models.PositiveBigIntegerField(
        default=21_000_000_000_000_000,
    )

    genesis_tx_digest = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )

    # Set only after on-chain verification that supply is permanently fixed.
    supply_fixed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["founder_account__handle"]

    def __str__(self):
        if self.founder_account_id:
            return (
                f"{self.name} ({self.symbol}) "
                f"for @{self.founder_account.handle}"
            )

        return f"{self.name} ({self.symbol})"


class CoinBakeryOrder(models.Model):
    """Durable independent coin-creation and payment obligation."""

    STATUS_AWAITING = "awaiting_payment"
    STATUS_PAID = "paid"
    STATUS_PUBLISHING = "publishing"
    STATUS_PUBLISHED = "published"
    STATUS_REVIEW = "review"

    STATUS_CHOICES = [
        (STATUS_AWAITING, "Awaiting payment"),
        (STATUS_PAID, "Paid — awaiting publication"),
        (STATUS_PUBLISHING, "Publishing"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_REVIEW, "Requires review"),
    ]

    id = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False,
    )

    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="coin_bakery_orders",
    )

    asset = models.OneToOneField(
        EconomyAsset,
        on_delete=models.PROTECT,
        related_name="bakery_order",
    )

    payment_intent = models.OneToOneField(
        PaymentIntent,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="bakery_order",
    )

    description = models.TextField(blank=True)
    recipient_address = models.CharField(max_length=66)

    image = models.ImageField(
        upload_to="coin_bakery/", max_length=255,
    )
    image_sha256 = models.CharField(max_length=64)
    image_url = models.URLField(max_length=512)

    price_usd = models.DecimalField(
        max_digits=18, decimal_places=2,
        default=Decimal("20.00"),
    )

    binding_sha256 = models.CharField(max_length=64)

    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_AWAITING,
        db_index=True,
    )

    paid_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price_usd=Decimal("20.00")),
                name="bakery_order_fixed_price",
            ),
        ]


class EconomyAssetDelivery(models.Model):
    """
    Durable FANZ record for an economy-asset delivery obligation.

    Blockchain submission is intentionally separate from PaymentIntent
    settlement because an external chain cannot participate in FANZ's
    PostgreSQL transaction.
    """

    STATUS_PENDING = "pending"
    STATUS_PREPARED = "prepared"
    STATUS_SUBMITTED = "submitted"
    STATUS_CONFIRMED = "confirmed"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PREPARED, "Prepared"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_FAILED, "Failed"),
    ]

    asset = models.ForeignKey(
        EconomyAsset,
        on_delete=models.PROTECT,
        related_name="deliveries",
    )

    payment_intent = models.OneToOneField(
        PaymentIntent,
        on_delete=models.PROTECT,
        related_name="economy_asset_delivery",
    )

    # Stable idempotency identity shared with the external chain adapter.
    submission_key = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )

    # Public sender identity only. Private signing material never belongs here.
    sender_address = models.CharField(
        max_length=128,
        null=True,
        blank=True,
    )

    recipient_address = models.CharField(
        max_length=128,
    )

    amount_base_units = models.PositiveBigIntegerField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )

    tx_digest = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.TextField(
        blank=True,
    )

    submitted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_base_units__gt=0),
                name="economy_asset_delivery_amount_positive",
            ),
        ]

    def __str__(self):
        return (
            f"{self.asset.symbol} delivery "
            f"#{self.pk} [{self.status}]"
        )

class CreatorEdgeRegistration(models.Model):
    """
    Public identity for a creator-operated TG Edge.

    FANZ stores registration identity and public custody
    information only. Creator private keys and signing
    credentials remain on creator-controlled hardware.
    """

    STATUS_ACTIVE = "active"
    STATUS_REVOKED = "revoked"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_REVOKED, "Revoked"),
    ]

    founder_account = models.ForeignKey(
        FounderAccount,
        on_delete=models.PROTECT,
        related_name="creator_edge_registrations",
    )

    edge_id = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )

    label = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    custody_address = models.CharField(
        max_length=128,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
    )

    registered_at = models.DateTimeField(
        auto_now_add=True,
    )

    last_seen_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return (
            f"TG Edge {self.edge_id} "
            f"for @{self.founder_account.handle}"
        )


class CreatorEdgeAuthChallenge(models.Model):
    """
    One-time wallet-signature challenge for authenticating
    a creator-operated TG Edge.

    The challenge contains public authentication material only.
    Creator private keys and signing credentials never enter FANZ.
    """

    edge = models.ForeignKey(
        CreatorEdgeRegistration,
        on_delete=models.PROTECT,
        related_name="auth_challenges",
    )

    nonce = models.CharField(
        max_length=128,
        unique=True,
    )

    message = models.TextField()

    expires_at = models.DateTimeField()

    consumed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return (
            f"TG Edge auth challenge #{self.pk} "
            f"for {self.edge.edge_id}"
        )


class CreatorExecutionRequest(models.Model):
    """
    Durable non-custodial handoff for a creator-owned
    EconomyAssetDelivery.

    FANZ records what must be delivered. The creator or an
    authorized creator-side TG Edge signs with the creator's
    own Sui key. Private creator signing material never belongs
    in FANZ.
    """

    STATUS_PENDING = "pending"
    STATUS_CLAIMED = "claimed"
    STATUS_SIGNED = "signed"
    STATUS_SUBMITTED = "submitted"
    STATUS_CONFIRMED = "confirmed"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CLAIMED, "Claimed"),
        (STATUS_SIGNED, "Signed"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_FAILED, "Failed"),
    ]

    delivery = models.OneToOneField(
        EconomyAssetDelivery,
        on_delete=models.PROTECT,
        related_name="creator_execution_request",
    )

    # Immutable public custody identity. No private key.
    custody_address = models.CharField(
        max_length=128,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )

    # Future TG Edge identity. This is an opaque public
    # registration/instance identifier, never a credential.
    claimed_by = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    claim_nonce = models.CharField(
        max_length=128,
        blank=True,
        default="",
    )

    tx_digest = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )

    last_error = models.TextField(
        blank=True,
    )

    claimed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    signed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    submitted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return (
            f"Creator execution for delivery "
            f"#{self.delivery_id} [{self.status}]"
        )


class FounderCart(models.Model):
    STATUS_OPEN = "open"
    STATUS_CHECKED_OUT = "checked_out"
    STATUS_ABANDONED = "abandoned"

    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_CHECKED_OUT, "Checked Out"),
        (STATUS_ABANDONED, "Abandoned"),
    ]

    purchaser = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_carts",
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_OPEN,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"Founder cart #{self.pk} "
            f"for @{self.purchaser.username}"
        )


class FounderCartItem(models.Model):
    MODE_SELF = "self"
    MODE_GIFT = "gift"

    PAYMENT_CREDITS = "credits"
    PAYMENT_BTC = "btc"
    PAYMENT_DOGE = "doge"
    PAYMENT_SUI = "sui"

    PAYMENT_METHOD_CHOICES = [
        (PAYMENT_CREDITS, "FANZ Credits"),
        (PAYMENT_BTC, "Bitcoin"),
        (PAYMENT_DOGE, "Dogecoin"),
        (PAYMENT_SUI, "SUI"),
    ]

    CHECKOUT_TIENDA = "tienda"
    CHECKOUT_SUI = "sui"

    CHECKOUT_SURFACE_CHOICES = [
        (CHECKOUT_TIENDA, "FANZ Tienda"),
        (CHECKOUT_SUI, "Sui Coin Bakery"),
    ]

    MODE_CHOICES = [
        (MODE_SELF, "For Me"),
        (MODE_GIFT, "Send as Gift"),
    ]

    STATUS_PENDING = "pending"
    STATUS_AVAILABLE = "available"
    STATUS_UNAVAILABLE = "unavailable"
    STATUS_SWAMP_SUGGESTED = "swamp_suggested"
    STATUS_QUOTED = "quoted"
    STATUS_PURCHASED = "purchased"
    STATUS_EXPIRED = "expired"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_AVAILABLE, "Available"),
        (STATUS_UNAVAILABLE, "Unavailable"),
        (
            STATUS_SWAMP_SUGGESTED,
            "Wasteland Suggested",
        ),
        (STATUS_QUOTED, "Quoted"),
        (STATUS_PURCHASED, "Purchased"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    cart = models.ForeignKey(
        FounderCart,
        on_delete=models.CASCADE,
        related_name="items",
    )

    wanted_handle = models.CharField(
        max_length=5,
    )

    # Buyer-private input. Never expose this as List Price.
    budget_credits = models.PositiveBigIntegerField()

    # Public offer produced by founder_vending.py.
    list_price_credits = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    payment_method = models.CharField(
        max_length=16,
        choices=PAYMENT_METHOD_CHOICES,
        default=PAYMENT_CREDITS,
    )

    payment_intent = models.OneToOneField(
        "PaymentIntent",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="founder_cart_item",
    )

    purchase_mode = models.CharField(
        max_length=8,
        choices=MODE_CHOICES,
        default=MODE_SELF,
    )

    # Where the checkout originated: Tienda or SUI Coin Bakery.
    # Nullable to avoid guessing historical origins; never null in
    # the active checkout path once wired through.
    checkout_origin = models.CharField(
        max_length=8,
        choices=CHECKOUT_SURFACE_CHOICES,
        null=True,
        blank=True,
    )

    # Preserve matching-coin obligations created under the legacy policy.
    legacy_matching_coin_allowed = models.BooleanField(
        default=True,
        db_default=True,
    )

    # Optional. No address means Founder purchase is still allowed,
    # but matching Fanz coin issuance remains dormant.
    sui_recipient_address = models.CharField(
        max_length=128,
        blank=True,
    )

    gift_recipient_name = models.CharField(
        max_length=150,
        blank=True,
    )

    gift_recipient_email = models.EmailField(
        blank=True,
    )

    gift_message = models.TextField(
        blank=True,
    )

    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    quoted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    reservation_expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    price_memory_expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "cart",
                    "wanted_handle",
                ],
                name=(
                    "unique_founder_handle_per_cart"
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(
                    budget_credits__gt=0
                ),
                name=(
                    "founder_cart_item_budget_positive"
                ),
            ),
        ]

    def clean(self):
        super().clean()

        self.wanted_handle = (
            validate_founder_handle(
                self.wanted_handle
            )
        )

        if (
            self.purchase_mode == self.MODE_GIFT
            and not self.gift_recipient_email
        ):
            raise ValidationError(
                "Gift purchases require a recipient email."
            )

    def save(self, *args, **kwargs):
        self.wanted_handle = (
            validate_founder_handle(
                self.wanted_handle
            )
        )

        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"@{self.wanted_handle} "
            f"in Founder cart #{self.cart_id}"
        )


class FounderGiftClaim(models.Model):
    STATUS_PENDING = "pending"
    STATUS_CLAIMED = "claimed"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CLAIMED, "Claimed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    cart_item = models.OneToOneField(
        FounderCartItem,
        on_delete=models.PROTECT,
        related_name="gift_claim",
    )

    founder_account = models.ForeignKey(
        FounderAccount,
        on_delete=models.PROTECT,
        related_name="gift_claims",
    )

    purchaser = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="purchased_founder_gifts",
    )

    recipient_name = models.CharField(
        max_length=150,
        blank=True,
    )

    recipient_email = models.EmailField()

    gift_message = models.TextField(
        blank=True,
    )

    suggested_sui_address = models.CharField(
        max_length=128,
        blank=True,
    )

    token_hash = models.CharField(
        max_length=64,
        unique=True,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )

    expires_at = models.DateTimeField()

    claimed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="claimed_founder_gifts",
    )

    claimed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"Founder gift @{self.founder_account.handle} "
            f"to {self.recipient_email}"
        )


class FounderVendingHold(models.Model):
    STATUS_HELD = "held"
    STATUS_RELEASED = "released"
    STATUS_CONSUMED = "consumed"

    STATUS_CHOICES = [
        (STATUS_HELD, "Held"),
        (STATUS_RELEASED, "Released"),
        (STATUS_CONSUMED, "Consumed"),
    ]

    cart_item = models.OneToOneField(
        FounderCartItem,
        on_delete=models.PROTECT,
        related_name="credit_hold",
    )

    wallet = models.ForeignKey(
        BidWallet,
        on_delete=models.PROTECT,
        related_name="founder_vending_holds",
    )

    # The buyer's declared budget, not the List Price.
    amount_credits = models.PositiveBigIntegerField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_HELD,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    amount_credits__gte=FOUNDER_FLOOR_CREDITS
                ),
                name=(
                    "founder_vending_hold_minimum_200_credits"
                ),
            ),
        ]

    def __str__(self):
        return (
            f"{self.amount_credits} cr held for "
            f"Founder cart item #{self.cart_item_id}"
        )


class FounderPriceMemory(models.Model):
    buyer_root = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_price_memories",
    )

    wanted_handle = models.CharField(
        max_length=4,
    )

    list_price_credits = models.PositiveBigIntegerField()

    expires_at = models.DateTimeField()

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "buyer_root",
                    "wanted_handle",
                ],
                name=(
                    "unique_founder_price_memory_per_buyer_handle"
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(
                    list_price_credits__gte=FOUNDER_FLOOR_CREDITS
                ),
                name=(
                    "founder_price_memory_minimum_200_credits"
                ),
            ),
        ]

    def save(self, *args, **kwargs):
        self.wanted_handle = validate_founder_handle(
            self.wanted_handle
        )

        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"@{self.wanted_handle} price memory "
            f"for @{self.buyer_root.username}: "
            f"{self.list_price_credits} cr"
        )

class SunsetCamCapture(models.Model):
    CAPTURE_MIDNIGHT = "midnight"
    CAPTURE_NIGHT_0230 = "night_0230"
    CAPTURE_MORNING = "morning"
    CAPTURE_MIDDAY = "midday"

    # Legacy single-sunset slot. Keep this value so existing
    # capture rows remain valid, but do not schedule new posts
    # into it.
    CAPTURE_SUNSET = "sunset"

    CAPTURE_SUNSET_1 = "sunset_1"
    CAPTURE_SUNSET_2 = "sunset_2"
    CAPTURE_SUNSET_3 = "sunset_3"
    CAPTURE_SUNSET_4 = "sunset_4"

    CAPTURE_TYPE_CHOICES = [
        (CAPTURE_MIDNIGHT, "Midnight"),
        (CAPTURE_NIGHT_0230, "Night 02:30"),
        (CAPTURE_MORNING, "Morning"),
        (CAPTURE_MIDDAY, "Midday"),
        (CAPTURE_SUNSET, "Sunset (legacy)"),
        (CAPTURE_SUNSET_1, "Sunset 1"),
        (CAPTURE_SUNSET_2, "Sunset 2"),
        (CAPTURE_SUNSET_3, "Sunset 3"),
        (CAPTURE_SUNSET_4, "Sunset 4"),
    ]

    local_date = models.DateField()

    capture_type = models.CharField(
        max_length=16,
        choices=CAPTURE_TYPE_CHOICES,
    )

    post = models.ForeignKey(
        FeedPost,
        on_delete=models.PROTECT,
        related_name="sunsetcam_captures",
    )

    captured_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = [
            "-local_date",
            "-captured_at",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "local_date",
                    "capture_type",
                ],
                name="unique_sunsetcam_capture_per_slot",
            ),
        ]

    def __str__(self):
        return (
            f"SunsetCam {self.local_date} "
            f"{self.capture_type} -> post #{self.post_id}"
        )


class ScheduledPublication(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_QUEUED = "queued"
    STATUS_PUBLISHING = "publishing"
    STATUS_PUBLISHED = "published"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_QUEUED, "Queued"),
        (STATUS_PUBLISHING, "Publishing"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_FAILED, "Failed"),
    ]

    publication_key = models.CharField(
        max_length=160,
        unique=True,
    )

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="scheduled_publications",
    )

    source_path = models.TextField(
        blank=True,
        default="",
    )

    media_asset = models.ForeignKey(
        "PlatformMediaAsset",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="scheduled_publications",
    )

    campaign_key = models.CharField(
        max_length=32,
        blank=True,
        default="",
    )

    referral_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
    )

    title = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    content = models.TextField(
        max_length=2000,
        blank=True,
        default="",
    )

    scheduled_for = models.DateTimeField(
        db_index=True,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
        db_index=True,
    )

    billing_retry_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    feed_post = models.OneToOneField(
        FeedPost,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="scheduled_publication",
    )

    published_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = [
            "scheduled_for",
            "id",
        ]

        indexes = [
            models.Index(
                fields=[
                    "status",
                    "scheduled_for",
                ],
                name="schedpub_status_due_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="published",
                        feed_post__isnull=False,
                        published_at__isnull=False,
                    )
                    |
                    ~models.Q(
                        status="published",
                    )
                ),
                name="schedpub_published_requires_post",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.creator.username} "
            f"{self.scheduled_for.isoformat()} "
            f"[{self.status}]"
        )


class CreatorEdgePublicationReceipt(models.Model):
    """
    Durable idempotency receipt for a publication requested by a
    creator-operated TG Edge.

    Authentication challenges are intentionally one-time. The
    publication key is the durable business idempotency key across
    authenticated retries.

    This model stores public publication identity only. Creator
    signing credentials never enter FANZ.
    """

    edge = models.ForeignKey(
        CreatorEdgeRegistration,
        on_delete=models.PROTECT,
        related_name="publication_receipts",
    )

    publication_key = models.CharField(
        max_length=160,
        unique=True,
    )

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="creator_edge_publication_receipts",
    )

    feed_post = models.OneToOneField(
        FeedPost,
        on_delete=models.PROTECT,
        related_name="creator_edge_publication_receipt",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return (
            f"TG Edge publication "
            f"{self.publication_key} "
            f"-> FeedPost #{self.feed_post_id}"
        )


class CreatorCaptionRecoveryState(models.Model):
    """
    Persistent state for historical AI creator caption recovery.

    A completed record must not be processed again.
    Original text is retained for explicit rollback.
    """

    STATUS_PENDING = "pending"
    STATUS_PROCESSING = "processing"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PROCESSING, "Processing"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_FAILED, "Failed"),
    ]

    publication = models.OneToOneField(
        "ScheduledPublication",
        on_delete=models.PROTECT,
        related_name="caption_recovery",
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    claimed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    lease_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    claim_token = models.UUIDField(
        null=True,
        blank=True,
    )

    original_snapshot = models.JSONField(
        null=True,
        blank=True,
    )

    recovered_translations = models.JSONField(
        null=True,
        blank=True,
    )


    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["status", "next_retry_at"],
                name="caption_recovery_retry_idx",
            ),
        ]

    def __str__(self):
        return (
            f"Caption recovery for publication "
            f"{self.publication_id}: {self.status}"
        )


class FeedPostLocalizationState(models.Model):
    """
    Persistent retry state for automatic feed post localization.

    A missing state row means the post has no recorded failures.
    """

    post = models.OneToOneField(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="localization_state",
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    last_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    audited_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "SHA-256 fingerprint of post and translation text "
            "after a successful localization audit."
        ),
    )


    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return (
            f"Localization state for post {self.post_id} "
            f"(failures={self.attempt_count})"
        )


class AutoPostConfiguration(models.Model):
    """Account-specific AutoPost settings; inert until enabled."""

    PERSONALITY_CHOICES = [
        ("flirty", "Flirty"),
        ("snarky", "Snarky"),
        ("savage", "Savage"),
        ("dominatrix", "Dominatrix"),
        ("friendly", "Friendly"),
        ("random", "Random — All Personalities"),
    ]

    account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="autopost_configuration",
    )
    enabled = models.BooleanField(default=False)

    BILLING_LEGACY = "legacy"
    BILLING_PAY_PER_POST = "pay_per_post"

    BILLING_MODE_CHOICES = [
        (BILLING_LEGACY, "Legacy"),
        (BILLING_PAY_PER_POST, "Pay per publication"),
    ]

    billing_mode = models.CharField(
        max_length=16,
        choices=BILLING_MODE_CHOICES,
        default=BILLING_LEGACY,
        db_default="legacy",
    )
    pay_per_post_authorized_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    public_next_check_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )
    public_last_error = models.TextField(
        blank=True,
        default="",
        db_default="",
    )
    personality = models.CharField(
        max_length=20,
        choices=PERSONALITY_CHOICES,
        default="snarky",
    )
    cta_every = models.PositiveSmallIntegerField(default=3)
    enabled_campaigns = models.JSONField(
        default=list,
        blank=True,
    )
    approved_hashtags = models.JSONField(
        default=list,
        blank=True,
    )
    interval_hours = models.PositiveSmallIntegerField(default=36)
    custom_cta_title = models.CharField(
        max_length=200,
        blank=True,
        default="",
    )
    custom_cta_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
    )
    next_sequence = models.PositiveIntegerField(default=1)
    next_media_index = models.PositiveIntegerField(default=0)

    def clean(self):
        from django.core.exceptions import ValidationError
        from django.core.validators import URLValidator
        from auctions.ai_services.autopost_suffixes import (
            CAMPAIGN_ORDER,
        )

        errors = {}

        if self.billing_mode == self.BILLING_PAY_PER_POST:
            if self.interval_hours != 24:
                errors["interval_hours"] = (
                    "Public AutoPost publishes once per 24 hours."
                )

            if self.enabled and self.pay_per_post_authorized_at is None:
                errors["enabled"] = (
                    "Explicit per-publication billing authorization required."
                )

        elif self.pay_per_post_authorized_at is not None:
            errors["pay_per_post_authorized_at"] = (
                "Public billing authorization requires pay-per-post mode."
            )

        if self.personality not in dict(self.PERSONALITY_CHOICES):
            errors["personality"] = "Unknown personality."

        if (
            self.personality == "random"
            and self.billing_mode != self.BILLING_PAY_PER_POST
        ):
            errors["personality"] = (
                "Random personality requires public AutoPost."
            )

        if not 1 <= self.cta_every <= 10:
            errors["cta_every"] = "Must be between 1 and 10."

        import re

        tags = self.approved_hashtags
        if not isinstance(tags, list):
            errors["approved_hashtags"] = "Expected a hashtag list."
        elif tags and (
            not 6 <= len(tags) <= 12
            or any(
                not isinstance(tag, str)
                or re.fullmatch(r"[A-Za-z0-9_]+", tag) is None
                for tag in tags
            )
            or len({tag.lower() for tag in tags}) != len(tags)
        ):
            errors["approved_hashtags"] = (
                "Provide 6 to 12 unique hashtags without #."
            )

        if self.interval_hours not in (24, 36, 48, 72):
            errors["interval_hours"] = "Invalid posting interval."

        if self.next_sequence < 1:
            errors["next_sequence"] = "Must be positive."

        if not isinstance(self.enabled_campaigns, list):
            errors["enabled_campaigns"] = "Expected a campaign list."
        elif (
            any(
                not isinstance(item, str)
                or item not in CAMPAIGN_ORDER
                for item in self.enabled_campaigns
            )
            or len(self.enabled_campaigns) != len(
                dict.fromkeys(
                    item
                    for item in self.enabled_campaigns
                    if isinstance(item, str)
                )
            )
        ):
            errors["enabled_campaigns"] = "Invalid campaigns."

        title = self.custom_cta_title.strip()
        url = self.custom_cta_url.strip()

        if bool(title) != bool(url):
            errors["custom_cta_url"] = (
                "Custom CTA requires both title and URL."
            )
        elif url:
            try:
                URLValidator(schemes=["https"])(url)
            except ValidationError:
                errors["custom_cta_url"] = "Invalid HTTPS URL."

        if isinstance(self.enabled_campaigns, list) and "custom" in self.enabled_campaigns and not (title and url):
            errors["enabled_campaigns"] = (
                "Custom campaign requires title and URL."
            )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"@{self.account.username} AutoPost"


class AutoPostPublication(models.Model):
    """Frozen AutoPost reservation; never directly claimed by legacy workers."""

    STATUS_RESERVED = "reserved"
    STATUS_PROCESSING = "processing"
    STATUS_READY = "ready"
    STATUS_PUBLISHED = "published"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_RESERVED, "Reserved"),
        (STATUS_PROCESSING, "Processing"),
        (STATUS_READY, "Ready"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_FAILED, "Failed"),
    ]

    configuration = models.ForeignKey(
        "AutoPostConfiguration",
        on_delete=models.PROTECT,
        related_name="publications",
    )
    publication_key = models.CharField(
        max_length=160,
        unique=True,
    )
    sequence_number = models.PositiveIntegerField()

    billing_mode = models.CharField(
        max_length=16,
        choices=AutoPostConfiguration.BILLING_MODE_CHOICES,
        default="legacy",
        db_default="legacy",
    )
    published_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    media_asset = models.ForeignKey(
        "PlatformMediaAsset",
        on_delete=models.PROTECT,
        related_name="autopost_publications",
    )
    scheduled_for = models.DateTimeField(db_index=True)
    personality = models.CharField(max_length=20)
    campaign = models.CharField(max_length=32, blank=True, default="")
    variant_index = models.PositiveSmallIntegerField(default=0)
    destination_url = models.URLField(max_length=500, blank=True, default="")
    suffix_translations = models.JSONField(
        null=True,
        blank=True,
    )
    reserved_hashtags = models.JSONField(
        default=list,
        blank=True,
    )
    translations = models.JSONField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_RESERVED,
        db_index=True,
    )
    feed_post = models.OneToOneField(
        "FeedPost",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="autopost_publication",
    )
    scheduled_publication = models.OneToOneField(
        "ScheduledPublication",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="autopost_reservation",
    )
    claim_token = models.UUIDField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["configuration", "sequence_number"],
                name="unique_autopost_account_sequence",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence_number__gte=1),
                name="autopost_positive_sequence",
            ),
        ]

    def __str__(self):
        return (
            f"@{self.configuration.account.username} "
            f"AutoPost #{self.sequence_number} [{self.status}]"
        )


class AutoPostEntitlement(models.Model):
    """Time-limited authorization for AutoPost Pro."""

    SOURCE_PAID = "paid"
    SOURCE_PILOT = "pilot"
    SOURCE_PLATFORM = "platform"

    SOURCE_CHOICES = [
        (SOURCE_PAID, "Paid subscription"),
        (SOURCE_PILOT, "Authorized pilot"),
        (SOURCE_PLATFORM, "Platform-managed creator"),
    ]

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="autopost_entitlements",
    )
    source = models.CharField(
        max_length=12,
        choices=SOURCE_CHOICES,
    )
    reference = models.CharField(
        max_length=160,
        unique=True,
    )
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    payment_transaction = models.OneToOneField(
        "WalletTransaction",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="autopost_entitlement",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("starts_at")),
                name="autopost_entitlement_valid_period",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        source="paid",
                        payment_transaction__isnull=False,
                    )
                    | models.Q(
                        source__in=["pilot", "platform"],
                        payment_transaction__isnull=True,
                    )
                ),
                name="autopost_entitlement_valid_source",
            ),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        errors = {}

        if self.expires_at <= self.starts_at:
            errors["expires_at"] = (
                "Expiration must follow the start date."
            )

        if self.source == self.SOURCE_PAID:
            if self.payment_transaction_id is None:
                errors["payment_transaction"] = (
                    "Paid entitlement requires a payment."
                )

        if self.source in (self.SOURCE_PILOT, self.SOURCE_PLATFORM):
            if self.payment_transaction_id is not None:
                errors["payment_transaction"] = (
                    "Non-paid entitlement cannot charge credits."
                )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return (
            f"@{self.account.username} "
            f"AutoPost {self.source} until {self.expires_at}"
        )


class CreatorPublishingAttempt(models.Model):
    """
    Durable ownership record for AI creator publishing.

    Separate from caption recovery and promotional publishing.
    No automatic retries or media deletion are performed here.
    """

    STATUS_ACTIVE = "active"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"
    STATUS_ABANDONED = "abandoned"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_FAILED, "Failed"),
        (STATUS_ABANDONED, "Abandoned"),
    ]

    publication = models.ForeignKey(
        "ScheduledPublication",
        on_delete=models.PROTECT,
        related_name="publishing_attempts",
    )

    token = models.UUIDField(
        unique=True,
    )

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
        db_index=True,
    )

    claimed_at = models.DateTimeField()

    lease_expires_at = models.DateTimeField(
        db_index=True,
    )

    media_namespace = models.CharField(
        max_length=255,
        unique=True,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["status", "lease_expires_at"],
                name="creator_pub_attempt_lease_idx",
            ),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["publication"],
                condition=models.Q(status="active"),
                name="unique_active_creator_pub_attempt",
            ),
        ]

    def __str__(self):
        return (
            f"Creator publishing attempt {self.token} "
            f"for publication {self.publication_id}: {self.status}"
        )


class AllTagsPromotion(models.Model):
    """
    Permanent FANZ hashtag distribution entitlement.

    Free promotions are limited to one per creator
    per rolling 24 hours by the billing service.
    Premium promotions have no frequency limit.
    """

    creator = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="alltags_promotions",
    )

    post = models.OneToOneField(
        FeedPost,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="alltags_promotion",
    )

    wallet_transaction = models.OneToOneField(
        WalletTransaction,
        on_delete=models.PROTECT,
        related_name="alltags_promotion",
    )

    premium_at_purchase = models.BooleanField(
        default=False,
        db_default=False,
        editable=False,
    )

    price_credits = models.PositiveIntegerField(
        default=20,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price_credits=20),
                name="alltags_promotion_price_20",
            ),
        ]

    def save(self, *args, **kwargs):
        from django.core.exceptions import ValidationError

        update_fields = kwargs.get("update_fields")

        writes_classification = (
            update_fields is None
            or "premium_at_purchase" in update_fields
        )

        if not self._state.adding and writes_classification:
            using = kwargs.get("using") or self._state.db

            stored = (
                type(self).objects.using(using)
                .values_list(
                    "premium_at_purchase", flat=True
                )
                .get(pk=self.pk)
            )

            if stored != self.premium_at_purchase:
                raise ValidationError(
                    "AllTags purchase classification is immutable."
                )

        return super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"#{self.pk} @{self.creator.username} "
            f"post={self.post_id}"
        )


class FeedPostSubmission(models.Model):
    """
    Idempotency record for interactive FANZ feed publishing.

    Each submission token can produce at most one post.
    """

    token = models.UUIDField(
        unique=True,
        editable=False,
    )

    creator = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="feed_post_submissions",
    )

    post = models.OneToOneField(
        FeedPost,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submission_record",
    )

    request_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    promotion_outcome = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"submission={self.token} "
            f"creator={self.creator_id} "
            f"post={self.post_id}"
        )


class LegacyAIPublicationLease(models.Model):
    """
    Durable preparation lease for FANZ-owned AI publications.

    A lease belongs to one ScheduledPublication draft.
    Only the current unexpired claim owner may finalize it.
    """

    publication = models.OneToOneField(
        "ScheduledPublication",
        on_delete=models.PROTECT,
        related_name="ai_preparation_lease",
    )

    claim_token = models.UUIDField(
        null=True,
        blank=True,
    )

    claimed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    lease_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    attempt_count = models.PositiveIntegerField(
        default=0,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return (
            f"AI preparation lease "
            f"publication={self.publication_id}"
        )


class PremiumPostCover(models.Model):
    """Public marketing artwork, separate from purchased media."""

    TEXT_POSITION_CHOICES = [
        ("top", "Top"),
        ("center", "Center"),
        ("bottom", "Bottom"),
    ]

    post = models.OneToOneField(
        FeedPost,
        on_delete=models.CASCADE,
        related_name="premium_cover",
    )

    artwork = models.ImageField(
        upload_to="feed/premium_covers/",
    )

    show_text = models.BooleanField(default=False)

    text_position = models.CharField(
        max_length=10,
        choices=TEXT_POSITION_CHOICES,
        default="bottom",
    )

    title_size = models.PositiveSmallIntegerField(
        default=56,
    )

    artwork_zoom = models.PositiveSmallIntegerField(
        default=100,
    )

    artwork_position_x = models.PositiveSmallIntegerField(
        default=50,
    )

    artwork_position_y = models.PositiveSmallIntegerField(
        default=50,
    )

    title_en = models.CharField(max_length=120, blank=True, default="")
    title_es = models.CharField(max_length=120, blank=True, default="")
    title_pt = models.CharField(max_length=120, blank=True, default="")

    subtitle_en = models.CharField(max_length=200, blank=True, default="")
    subtitle_es = models.CharField(max_length=200, blank=True, default="")
    subtitle_pt = models.CharField(max_length=200, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    title_size__gte=32,
                    title_size__lte=96,
                ),
                name="premium_cover_title_size_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    artwork_zoom__gte=100,
                    artwork_zoom__lte=300,
                ),
                name="premium_cover_zoom_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    artwork_position_x__gte=0,
                    artwork_position_x__lte=100,
                ),
                name="premium_cover_x_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    artwork_position_y__gte=0,
                    artwork_position_y__lte=100,
                ),
                name="premium_cover_y_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    text_position__in=[
                        "top", "center", "bottom",
                    ],
                ),
                name="premium_cover_text_position_valid",
            ),
        ]

    def __str__(self):
        return f"Premium cover for post {self.post_id}"


class AutoPostPublicationBillingReceipt(models.Model):
    """Durable billing receipt for one scheduled publication."""

    publication = models.OneToOneField(
        "ScheduledPublication",
        on_delete=models.PROTECT,
        related_name="billing_receipt",
        null=True,
        blank=True,
    )

    public_publication = models.OneToOneField(
        "AutoPostPublication",
        on_delete=models.PROTECT,
        related_name="publication_billing_receipt",
        null=True,
        blank=True,
    )

    payment_transaction = models.OneToOneField(
        "WalletTransaction",
        on_delete=models.PROTECT,
        related_name="autopost_publication_receipt",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        publication__isnull=False,
                        public_publication__isnull=True,
                    )
                    | models.Q(
                        publication__isnull=True,
                        public_publication__isnull=False,
                    )
                ),
                name="autopost_receipt_exactly_one_publication",
            ),
        ]

class PaymentQRPreset(models.Model):
    """
    One reusable phrase stored in English, Spanish and Brazilian Portuguese.

    Placement booleans control where the same phrase may appear.
    Maximum permitted length equals the strictest enabled placement:
        title        → 60 chars
        subtitle     → 100 chars
        bottom_message → 250 chars
    """

    class Meta:
        verbose_name = "Payment QR Preset"
        verbose_name_plural = "Payment QR Presets"
        ordering = ["display_order", "pk"]

    slug = models.SlugField(
        max_length=80,
        unique=True,
        help_text="Stable identifier; never changes after creation.",
    )
    text_en = models.TextField()
    text_es = models.TextField()
    text_pt = models.TextField()
    available_for_title = models.BooleanField(default=False)
    available_for_subtitle = models.BooleanField(default=False)
    available_for_bottom_message = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        errors = {}

        # --- every translation must contain non-whitespace ---
        for field_name in ("text_en", "text_es", "text_pt"):
            value = getattr(self, field_name)
            if not value or not value.strip():
                errors[field_name] = (
                    "Translation must be non-empty and contain at "
                    "least one non-whitespace character."
                )

        # --- require at least one enabled placement ---
        enabled = [
            f for f, v in [
                ("title", self.available_for_title),
                ("subtitle", self.available_for_subtitle),
                ("bottom_message", self.available_for_bottom_message),
            ] if v
        ]
        if not enabled:
            errors["__all__"] = (
                "At least one placement (title, subtitle, or "
                "bottom-message) must be enabled."
            )

        # --- max length = strictest enabled placement ---
        length_map = {
            "title": 60,
            "subtitle": 100,
            "bottom_message": 250,
        }
        if enabled:
            max_len = min(length_map[p] for p in enabled)
            for field_name in ("text_en", "text_es", "text_pt"):
                value = getattr(self, field_name)
                if value and len(value.strip()) > max_len:
                    errors[field_name] = (
                        f"Text must not exceed {max_len} characters."
                    )

        if errors:
            raise ValidationError(errors)

    def get_text(self, language_code=None):
        """Return exactly ONE localized phrase for *language_code*.

        Supports ``en``, ``es``, ``pt`` and their uppercase or regional
        variants (e.g. ``PT-BR``).  Unsupported codes fall back to English.
        """
        normalized = (
            (language_code or "")
            .strip()
            .lower()
            .replace("_", "-")
            .split("-", 1)[0]
        )
        lang_map = {
            "en": "text_en",
            "es": "text_es",
            "pt": "text_pt",
        }
        field_name = lang_map.get(normalized, "text_en")
        return getattr(self, field_name, "").strip() or ""

    def __str__(self):
        return f"[{self.slug}] {self.get_text('en') or str(self.pk)}"


class AffiliateCommission(models.Model):
    """One direct-referral earning from an eligible paid event."""

    SOURCE_CHOICES = [
        ("credit_purchase", "FANZ Credit purchase"),
        ("founder_sale", "Original Founder sale"),
        ("autopost_publication", "Paid AutoPoster publication"),
    ]

    source_kind = models.CharField(
        max_length=32, choices=SOURCE_CHOICES,
    )
    source_id = models.PositiveBigIntegerField()

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    affiliate = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    customer_id_snapshot = models.PositiveBigIntegerField(
        editable=False,
    )
    affiliate_id_snapshot = models.PositiveBigIntegerField(
        editable=False,
    )

    source_credits = models.PositiveIntegerField()
    commission_credits = models.DecimalField(
        max_digits=20, decimal_places=2,
    )
    earned_at = models.DateTimeField(
        auto_now_add=True, db_index=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["affiliate", "earned_at"],
                name="aff_earning_owner_time_idx",
            ),
            models.Index(
                fields=["affiliate_id_snapshot", "earned_at"],
                name="aff_snapshot_earned_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["source_kind", "source_id"],
                name="aff_unique_source_event",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source_kind__in=[
                        "credit_purchase",
                        "founder_sale",
                        "autopost_publication",
                    ],
                    source_id__gt=0,
                    source_credits__gt=0,
                    commission_credits__gt=0,
                    commission_credits__lte=models.F(
                        "source_credits"
                    ),
                ),
                name="aff_positive_earning",
            ),
            models.CheckConstraint(
                condition=~models.Q(
                    customer_id_snapshot=models.F(
                        "affiliate_id_snapshot"
                    ),
                ),
                name="aff_no_self_commission",
            ),
        ]


class AffiliateWeeklyPayout(models.Model):
    """Durable receipt for a treasury-funded weekly transfer."""

    affiliate = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    affiliate_id_snapshot = models.PositiveBigIntegerField(
        editable=False,
    )
    week_end = models.DateTimeField()
    amount_credits = models.PositiveIntegerField()

    payment_transaction = models.OneToOneField(
        "WalletTransaction",
        on_delete=models.PROTECT,
        related_name="affiliate_weekly_payout",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["affiliate_id_snapshot", "week_end"],
                name="aff_unique_weekly_payout",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_credits__gt=0),
                name="aff_positive_payout",
            ),
        ]


class AffiliatePayoutAllocation(models.Model):
    """Exact portion of one earning included in one weekly payout."""

    payout = models.ForeignKey(
        AffiliateWeeklyPayout,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    commission = models.ForeignKey(
        AffiliateCommission,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    amount_credits = models.DecimalField(
        max_digits=20, decimal_places=2,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["payout", "commission"],
                name="aff_unique_payout_event",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_credits__gt=0),
                name="aff_positive_allocation",
            ),
        ]


class AffiliateCommissionReversal(models.Model):
    """Exceptional reversal; never debit the affiliate wallet."""

    commission = models.OneToOneField(
        AffiliateCommission,
        on_delete=models.PROTECT,
        related_name="exceptional_reversal",
    )
    verification_reference = models.CharField(
        max_length=160, unique=True,
    )
    reason = models.CharField(max_length=255)

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    verified_by_id_snapshot = models.PositiveBigIntegerField(
        editable=False,
    )

    paid_credits = models.DecimalField(
        max_digits=20, decimal_places=2,
    )
    cancelled_credits = models.DecimalField(
        max_digits=20, decimal_places=2,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        paid_credits__gte=0,
                        cancelled_credits__gte=0,
                        verified_by_id_snapshot__gt=0,
                    )
                    & (
                        models.Q(paid_credits__gt=0)
                        | models.Q(cancelled_credits__gt=0)
                    )
                ),
                name="aff_valid_reversal_amounts",
            ),
        ]


class BTCForeverOrder(models.Model):
    """An independent BTC message and its commercial obligation."""

    STATUS_CHOICES = [
        ("review", "Awaiting content review"),
        ("rejected", "Rejected"),
        ("approved", "Approved for payment"),
        ("awaiting_payment", "Awaiting payment"),
        ("payment_review", "Payment verification required"),
        ("paid", "Verified payment"),
        ("prepared", "Publication prepared"),
        ("submitted", "Publication submitted"),
        ("confirmed", "Publication confirmed"),
        ("reorg", "Blockchain confirmation changed"),
    ]

    id = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False,
    )

    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="btc_forever_orders",
    )

    payment_intent = models.OneToOneField(
        PaymentIntent,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="btc_forever_order",
    )

    message = models.CharField(max_length=75)

    payment_method = models.CharField(
        max_length=8,
        blank=True,
        default="",
        choices=[
            ("btc", "BTC"),
            ("doge", "DOGE"),
            ("sui", "SUI"),
        ],
    )

    payment_binding_sha256 = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    binding_sha256 = models.CharField(max_length=64)

    price_usd = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=Decimal("7.00"),
    )

    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default="review",
        db_index=True,
    )

    consented_at = models.DateTimeField()

    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="btc_forever_reviewed_orders",
    )

    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_binding_sha256 = models.CharField(
        max_length=64, blank=True, default="",
    )

    customer_authorized_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    customer_authorized_binding_sha256 = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    paid_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price_usd=Decimal("7.00")),
                name="btc_forever_fixed_price",
            ),
        ]


class BTCForeverPublication(models.Model):
    """Private signed-transaction and verified receipt journal."""

    order = models.OneToOneField("BTCForeverOrder", on_delete=models.PROTECT, related_name="publication")
    id = models.BigAutoField(primary_key=True, serialize=False)
    network = models.CharField(max_length=8)
    binding_sha256 = models.CharField(max_length=64)
    message_sha256 = models.CharField(max_length=64)
    txid = models.CharField(max_length=64, unique=True)
    signed_hex = models.TextField(editable=False)
    status = models.CharField(max_length=12, default="prepared", choices=[("prepared", "Prepared"), ("submitted", "Submitted"), ("confirmed", "Confirmed"), ("reorg", "Reorganization")])
    op_return_vout = models.PositiveIntegerField()
    fee_sats = models.PositiveBigIntegerField(null=True, blank=True)
    block_height = models.PositiveBigIntegerField(null=True, blank=True)
    block_hash = models.CharField(max_length=64, blank=True, default="")
    block_transaction_count = models.PositiveIntegerField(null=True, blank=True)
    block_tx_index = models.PositiveIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)
    visible = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class BTCForeverPaymentClaim(models.Model):
    """A blockchain payment identity reserved to one Forever order."""

    id = models.BigAutoField(primary_key=True)

    order = models.ForeignKey(
        BTCForeverOrder,
        on_delete=models.PROTECT,
        related_name="payment_claims",
    )

    rail = models.CharField(max_length=16)
    external_id = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["rail", "external_id"],
                name="btc_forever_unique_payment_claim",
            ),
        ]


class BTCForeverPublicationInput(models.Model):
    """Durable reservation of one publisher funding output."""

    id = models.BigAutoField(primary_key=True)

    publication = models.ForeignKey(
        BTCForeverPublication,
        on_delete=models.PROTECT,
        related_name="inputs",
    )

    network = models.CharField(max_length=8)

    previous_txid = models.CharField(max_length=64)

    previous_vout = models.PositiveBigIntegerField()

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "network",
                    "previous_txid",
                    "previous_vout",
                ],
                name="btc_forever_unique_pub_input",
            ),
        ]


class BTCForeverSubmissionAttempt(models.Model):
    """One irreversible submission claim per mainnet publication."""

    id = models.BigAutoField(primary_key=True)

    publication = models.OneToOneField(
        BTCForeverPublication,
        on_delete=models.PROTECT,
        related_name="submission_attempt",
    )

    txid = models.CharField(max_length=64, unique=True)

    binding_sha256 = models.CharField(max_length=64)

    signed_sha256 = models.CharField(max_length=64)

    state = models.CharField(
        max_length=8,
        choices=[
            ("claimed", "Submission claimed"),
            ("accepted", "Submission acknowledged"),
        ],
        default="claimed",
    )

    claimed_at = models.DateTimeField(auto_now_add=True)

    accepted_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        state="claimed",
                        accepted_at__isnull=True,
                    )
                    | models.Q(
                        state="accepted",
                        accepted_at__isnull=False,
                    )
                ),
                name="btc_forever_submission_attempt_state",
            ),
        ]
