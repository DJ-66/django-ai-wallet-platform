from datetime import timedelta
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone

from auctions.ai_services.autopost_finalization import (
    publish_ready_autopost,
)
from auctions.ai_services.autopost_publication_billing import (
    InsufficientPublicationCredits,
)
from auctions.models import (
    AutoPostConfiguration,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    BidWallet,
    FeedPost,
    FeedPostTranslation,
    FounderAccount,
    PlatformMediaAsset,
    WalletTransaction,
)
from auctions.utils import get_system_wallet


TAGS = ["FANZ", "Creator", "Photo", "Life", "Art", "Explore"]


class PublicAutoPostPaymentTests(TestCase):

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        media = override_settings(MEDIA_ROOT=temp.name)
        media.enable()
        self.addCleanup(media.disable)

        self.user = get_user_model().objects.create_user(
            username="public_wellness_creator",
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.user
        )
        self.wallet.credits = 20
        self.wallet.save(update_fields=["credits"])

        self.platform = get_system_wallet()
        self.platform.credits = 0
        self.platform.save(update_fields=["credits"])

        self.config = AutoPostConfiguration.objects.create(
            account=self.user,
            enabled=True,
            billing_mode="pay_per_post",
            interval_hours=24,
            pay_per_post_authorized_at=timezone.now(),
            approved_hashtags=TAGS,
            personality="snarky",
        )

        self.asset = PlatformMediaAsset.objects.create(
            account=self.user,
            sha256="f" * 64,
        )

        image = BytesIO()
        Image.new("RGB", (640, 800), (120, 140, 160)).save(
            image, format="JPEG"
        )

        self.asset.image.save(
            "wellness.jpg",
            ContentFile(image.getvalue()),
            save=True,
        )

        self.publication = self.make_publication(1)

    def make_publication(self, sequence):
        suffixes = {
            "en": "Stay curious.",
            "es": "Sigue explorando.",
            "pt": "Continue explorando.",
        }

        tags = " ".join(f"#{tag}" for tag in TAGS)

        return AutoPostPublication.objects.create(
            configuration=self.config,
            publication_key=f"public-autopost-{self.user.pk}-{sequence}",
            sequence_number=sequence,
            billing_mode="pay_per_post",
            media_asset=self.asset,
            scheduled_for=timezone.now() - timedelta(minutes=1),
            personality="snarky",
            suffix_translations=suffixes,
            reserved_hashtags=TAGS,
            status=AutoPostPublication.STATUS_READY,
            translations={
                lang: {
                    "title": "A peaceful moment",
                    "content": (
                        "Beautiful moment.\n"
                        + suffixes[lang]
                        + "\n\n" + tags
                    ),
                }
                for lang in ("en", "es", "pt")
            },
        )

    def assert_balances(self, customer, platform):
        self.wallet.refresh_from_db()
        self.platform.refresh_from_db()

        self.assertEqual(self.wallet.credits, customer)
        self.assertEqual(self.platform.credits, platform)

    def assert_unpublished(self):
        self.publication.refresh_from_db()

        self.assertEqual(self.publication.status, "ready")
        self.assertIsNone(self.publication.feed_post_id)
        self.assertIsNone(self.publication.published_at)

        self.assertFalse(
            FeedPost.objects.filter(user=self.user).exists()
        )
        self.assertFalse(
            AutoPostPublicationBillingReceipt.objects.filter(
                public_publication=self.publication
            ).exists()
        )

        self.assertTrue(
            self.asset.image.storage.exists(self.asset.image.name)
        )

    def test_seventh_hashtag_in_localized_title_rejected(self):
        translations = self.publication.translations
        translations["es"]["title"] += " #ExtraHashtag"

        self.publication.translations = translations
        self.publication.save(update_fields=["translations"])

        with self.assertRaises(ValidationError):
            publish_ready_autopost(self.publication.pk)

        self.assert_unpublished()
        self.assert_balances(20, 0)

    def test_existing_hashtag_in_title_does_not_increase_unique_count(self):
        translations = self.publication.translations
        translations["en"]["title"] += " #FANZ"

        self.publication.translations = translations
        self.publication.save(update_fields=["translations"])

        publish_ready_autopost(self.publication.pk)

        self.assert_balances(15, 5)
        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.count(),
            1,
        )

    def test_standard_account_charged_five_credits(self):
        post = publish_ready_autopost(self.publication.pk)

        self.assert_balances(15, 5)

        receipt = AutoPostPublicationBillingReceipt.objects.get(
            public_publication=self.publication
        )

        self.assertEqual(receipt.payment_transaction.amount, 5)
        self.assertIsNone(receipt.publication_id)
        self.assertEqual(post.user_id, self.user.pk)

    def test_founder_account_charged_three_credits(self):
        self.user.username = "qxyz"
        self.user.save(update_fields=["username"])

        FounderAccount.objects.create(
            handle="qxyz",
            current_account=self.user,
            owner_root=self.user,
            status=FounderAccount.STATUS_OWNED,
        )

        publish_ready_autopost(self.publication.pk)

        self.assert_balances(17, 3)

        receipt = AutoPostPublicationBillingReceipt.objects.get(
            public_publication=self.publication
        )

        self.assertEqual(receipt.payment_transaction.amount, 3)

    def test_duplicate_execution_charges_only_once(self):
        first = publish_ready_autopost(self.publication.pk)
        second = publish_ready_autopost(self.publication.pk)

        self.assertEqual(first.pk, second.pk)
        self.assert_balances(15, 5)

        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.filter(
                public_publication=self.publication
            ).count(),
            1,
        )

    def test_insufficient_credits_roll_back_entire_publication(self):
        self.wallet.credits = 4
        self.wallet.save(update_fields=["credits"])

        with self.assertRaises(InsufficientPublicationCredits):
            publish_ready_autopost(self.publication.pk)

        self.assert_balances(4, 0)
        self.assert_unpublished()

    def test_replenished_credits_allow_retry(self):
        self.wallet.credits = 0
        self.wallet.save(update_fields=["credits"])

        with self.assertRaises(InsufficientPublicationCredits):
            publish_ready_autopost(self.publication.pk)

        self.wallet.credits = 10
        self.wallet.save(update_fields=["credits"])

        publish_ready_autopost(self.publication.pk)

        self.assert_balances(5, 5)

    def test_revoked_authorization_blocks_publication(self):
        self.config.pay_per_post_authorized_at = None
        self.config.save(
            update_fields=["pay_per_post_authorized_at"]
        )

        with self.assertRaises(ValidationError):
            publish_ready_autopost(self.publication.pk)

        self.assert_balances(20, 0)
        self.assert_unpublished()

    def test_disabled_media_blocks_publication(self):
        self.asset.is_active = False
        self.asset.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            publish_ready_autopost(self.publication.pk)

        self.assert_balances(20, 0)
        self.assert_unpublished()

    def test_second_publication_within_24_hours_is_blocked(self):
        publish_ready_autopost(self.publication.pk)

        second = self.make_publication(2)

        with self.assertRaises(ValidationError):
            publish_ready_autopost(second.pk)

        self.assert_balances(15, 5)

        second.refresh_from_db()
        self.assertIsNone(second.feed_post_id)

    def test_payment_transaction_failure_rolls_back_all_writes(self):
        with patch.object(
            WalletTransaction.objects,
            "create",
            side_effect=RuntimeError("Simulated payment failure"),
        ):
            with self.assertRaises(RuntimeError):
                publish_ready_autopost(self.publication.pk)

        self.assert_balances(20, 0)
        self.assert_unpublished()

    def test_translation_failure_prevents_billing(self):
        with patch.object(
            FeedPostTranslation.objects,
            "create",
            side_effect=RuntimeError("Simulated translation failure"),
        ):
            with self.assertRaises(RuntimeError):
                publish_ready_autopost(self.publication.pk)

        self.assert_balances(20, 0)
        self.assert_unpublished()

    def test_billing_mode_mismatch_blocks_publication(self):
        self.publication.billing_mode = "legacy"
        self.publication.save(update_fields=["billing_mode"])

        with self.assertRaises(ValidationError):
            publish_ready_autopost(self.publication.pk)

        self.assert_balances(20, 0)
        self.assert_unpublished()
