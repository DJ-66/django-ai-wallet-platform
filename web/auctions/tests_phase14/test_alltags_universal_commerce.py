"""Permanent Universal AllTags commercial policy tests."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from auctions.alltags_services import (
    AllTagsPromotionDenied,
    purchase_alltags_promotion,
)
from auctions.models import (
    AllTagsPromotion,
    BidWallet,
    FeedPost,
    Hashtag,
    WalletTransaction,
)
from auctions.services import (
    get_public_hashtag_posts,
    get_public_hashtag_post_count,
)
from auctions.utils import get_system_wallet


class UniversalAllTagsCommerceTests(TestCase):

    def setUp(self):
        self.creator = User.objects.create_user(
            username="UniversalMerchant",
            password="test-password",
        )
        self.wallet = BidWallet.objects.create(
            user=self.creator,
            credits=5000,
        )
        self.platform = get_system_wallet()

        self.organic_tag = Hashtag.objects.create(
            name="albums",
        )
        self.other_tag = Hashtag.objects.create(
            name="travel",
        )

    def make_post(self, premium=True, public=True):
        post = FeedPost.objects.create(
            user=self.creator,
            title="Commercial test product",
            content="Synthetic product description",
            image="feed/test-product.webp",
            is_public=public,
            is_paid=premium,
            unlock_price=100 if premium else 0,
        )
        post.hashtags.add(self.organic_tag)
        return post

    def promote(self, post):
        return purchase_alltags_promotion(
            creator=self.creator,
            post=post,
        )

    def test_twenty_premium_products_cost_400_credits(self):
        platform_before = self.platform.credits

        for _ in range(20):
            promotion = self.promote(self.make_post())
            self.assertTrue(promotion.premium_at_purchase)
            self.assertEqual(promotion.price_credits, 20)
            self.assertEqual(
                promotion.wallet_transaction.amount, 20
            )

        self.wallet.refresh_from_db()
        self.platform.refresh_from_db()

        self.assertEqual(self.wallet.credits, 4600)
        self.assertEqual(
            self.platform.credits,
            platform_before + 400,
        )
        self.assertEqual(
            AllTagsPromotion.objects.filter(
                creator=self.creator,
                premium_at_purchase=True,
            ).count(),
            20,
        )

    def test_premium_does_not_consume_free_allowance(self):
        for _ in range(3):
            self.promote(self.make_post())

        free = self.promote(
            self.make_post(premium=False)
        )

        self.assertFalse(free.premium_at_purchase)

        self.promote(self.make_post())

        with self.assertRaises(
            AllTagsPromotionDenied
        ) as caught:
            self.promote(
                self.make_post(premium=False)
            )

        self.assertEqual(
            caught.exception.reason,
            AllTagsPromotionDenied.DAILY_LIMIT,
        )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4900)

    def test_free_cooldown_exact_boundary(self):
        now = timezone.now()

        first = self.promote(
            self.make_post(premium=False)
        )

        AllTagsPromotion.objects.filter(
            pk=first.pk
        ).update(
            created_at=now - timedelta(
                hours=24, seconds=-1
            )
        )

        with patch(
            "auctions.alltags_services.timezone.now",
            return_value=now,
        ):
            with self.assertRaises(
                AllTagsPromotionDenied
            ):
                self.promote(
                    self.make_post(premium=False)
                )

        AllTagsPromotion.objects.filter(
            pk=first.pk
        ).update(
            created_at=now - timedelta(hours=24)
        )

        with patch(
            "auctions.alltags_services.timezone.now",
            return_value=now,
        ):
            self.promote(
                self.make_post(premium=False)
            )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4960)

    def test_duplicate_premium_purchase_not_charged(self):
        post = self.make_post()
        self.promote(post)

        with self.assertRaises(ValidationError):
            self.promote(post)

        self.wallet.refresh_from_db()

        self.assertEqual(self.wallet.credits, 4980)
        self.assertEqual(
            AllTagsPromotion.objects.filter(
                post=post
            ).count(),
            1,
        )
        self.assertEqual(
            WalletTransaction.objects.filter(
                reference=f"alltags:post:{post.pk}"
            ).count(),
            1,
        )

    def test_private_posts_cannot_purchase(self):
        for premium in (False, True):
            with self.subTest(premium=premium):
                with self.assertRaises(
                    AllTagsPromotionDenied
                ):
                    self.promote(
                        self.make_post(
                            premium=premium,
                            public=False,
                        )
                    )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 5000)

    def test_insufficient_premium_balance(self):
        self.wallet.credits = 19
        self.wallet.save(update_fields=["credits"])

        post = self.make_post()

        with self.assertRaises(
            AllTagsPromotionDenied
        ) as caught:
            self.promote(post)

        self.assertEqual(
            caught.exception.reason,
            AllTagsPromotionDenied.INSUFFICIENT_CREDITS,
        )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 19)
        self.assertFalse(
            AllTagsPromotion.objects.filter(
                post=post
            ).exists()
        )
        self.assertFalse(
            WalletTransaction.objects.filter(
                reference=f"alltags:post:{post.pk}"
            ).exists()
        )

    def test_organic_premium_discovery(self):
        post = self.make_post()

        self.assertTrue(
            get_public_hashtag_posts(self.organic_tag)
            .filter(pk=post.pk).exists()
        )
        self.assertFalse(
            get_public_hashtag_posts(self.other_tag)
            .filter(pk=post.pk).exists()
        )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 5000)

    def test_premium_syndication_deduplicated(self):
        post = self.make_post()
        self.promote(post)

        for tag in (self.organic_tag, self.other_tag):
            ids = list(
                get_public_hashtag_posts(tag)
                .values_list("pk", flat=True)
            )

            self.assertEqual(ids.count(post.pk), 1)
            self.assertEqual(
                get_public_hashtag_post_count(tag),
                1,
            )

    def test_private_promoted_premium_hidden(self):
        post = self.make_post()
        promotion = self.promote(post)

        post.is_public = False
        post.save(update_fields=["is_public"])

        for tag in (self.organic_tag, self.other_tag):
            self.assertFalse(
                get_public_hashtag_posts(tag)
                .filter(pk=post.pk).exists()
            )
            self.assertEqual(
                get_public_hashtag_post_count(tag), 0
            )

        promotion.refresh_from_db()
        self.assertTrue(promotion.premium_at_purchase)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)

    def test_deleted_promoted_premium_hidden(self):
        post = self.make_post()
        promotion = self.promote(post)

        FeedPost.all_objects.filter(
            pk=post.pk
        ).update(
            deleted_at=timezone.now()
        )

        for tag in (self.organic_tag, self.other_tag):
            self.assertFalse(
                get_public_hashtag_posts(tag)
                .filter(pk=post.pk).exists()
            )

        promotion.refresh_from_db()
        self.assertTrue(promotion.premium_at_purchase)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)

    def test_free_purchase_classification_survives_edit(self):
        post = self.make_post(premium=False)
        promotion = self.promote(post)

        post.is_paid = True
        post.unlock_price = 100
        post.save(
            update_fields=["is_paid", "unlock_price"]
        )

        promotion.refresh_from_db()
        self.assertFalse(promotion.premium_at_purchase)

        with self.assertRaises(
            AllTagsPromotionDenied
        ):
            self.promote(
                self.make_post(premium=False)
            )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)


    def test_public_premium_text_post_eligible(self):
        post = self.make_post()
        post.image = ""
        post.save(update_fields=["image"])

        self.assertTrue(post.is_public)
        self.assertTrue(post.is_paid)

        promotion = self.promote(post)

        self.assertTrue(promotion.premium_at_purchase)
        self.assertEqual(promotion.price_credits, 20)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)

        self.assertTrue(
            get_public_hashtag_posts(self.organic_tag)
            .filter(pk=post.pk).exists()
        )

    def test_media_removal_preserves_public_promotion(self):
        post = self.make_post()
        promotion = self.promote(post)

        post.image = ""
        post.save(update_fields=["image"])

        for tag in (self.organic_tag, self.other_tag):
            self.assertTrue(
                get_public_hashtag_posts(tag)
                .filter(pk=post.pk).exists()
            )

        promotion.refresh_from_db()
        self.assertTrue(promotion.premium_at_purchase)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)

        post.is_public = False
        post.save(update_fields=["is_public"])

        self.assertFalse(
            get_public_hashtag_posts(self.other_tag)
            .filter(pk=post.pk).exists()
        )

        post.is_public = True
        post.save(update_fields=["is_public"])

        self.assertTrue(
            get_public_hashtag_posts(self.other_tag)
            .filter(pk=post.pk).exists()
        )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)

    def test_inactive_media_preserves_public_post_eligibility(self):
        from auctions.models import FeedPostMedia

        post = self.make_post()
        post.image = ""
        post.save(update_fields=["image"])

        FeedPostMedia.objects.create(
            post=post,
            file="feed/inactive-product.mp3",
            media_type=FeedPostMedia.MEDIA_TYPE_AUDIO,
            is_active=False,
        )

        promotion = self.promote(post)

        self.assertTrue(promotion.premium_at_purchase)

        self.assertTrue(
            get_public_hashtag_posts(self.organic_tag)
            .filter(pk=post.pk).exists()
        )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)


    def test_purchase_classification_cannot_be_changed(self):
        for premium in (False, True):
            with self.subTest(premium=premium):
                promotion = self.promote(
                    self.make_post(premium=premium)
                )

                promotion.premium_at_purchase = not premium

                with self.assertRaises(ValidationError):
                    promotion.save(
                        update_fields=["premium_at_purchase"]
                    )

                promotion.refresh_from_db()

                self.assertEqual(
                    promotion.premium_at_purchase,
                    premium,
                )

                self.assertEqual(
                    promotion.wallet_transaction.amount,
                    20,
                )

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4960)

    def test_full_save_cannot_reclassify_purchase(self):
        promotion = self.promote(self.make_post())

        promotion.premium_at_purchase = False

        with self.assertRaises(ValidationError):
            promotion.save()

        promotion.refresh_from_db()

        self.assertTrue(promotion.premium_at_purchase)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 4980)


from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class AllTagsMigrationPreservationTests(TransactionTestCase):

    def test_historical_promotions_preserved_on_upgrade(self):
        old_target = [
            ("auctions", "0135_premium_post_cover")
        ]

        new_target = [
            ("auctions", "0136_alltags_premium_at_purchase")
        ]

        executor = MigrationExecutor(connection)

        latest_targets = executor.loader.graph.leaf_nodes()

        def restore_latest_schema():
            MigrationExecutor(connection).migrate(latest_targets)
            self.assertFalse(
                MigrationExecutor(connection).migration_plan(
                    latest_targets
                )
            )

        self.addCleanup(restore_latest_schema)

        executor.migrate(old_target)

        old_apps = executor.loader.project_state(
            old_target
        ).apps

        OldPromotion = old_apps.get_model(
            "auctions", "AllTagsPromotion"
        )

        OldPost = old_apps.get_model(
            "auctions", "FeedPost"
        )

        OldWallet = old_apps.get_model(
            "auctions", "BidWallet"
        )

        OldTransaction = old_apps.get_model(
            "auctions", "WalletTransaction"
        )

        from auctions.utils import SYSTEM_WALLET_USERNAME

        OldUser = old_apps.get_model("auth", "User")

        creator = OldUser.objects.create(
            username="MigrationMerchant",
            password="!",
        )

        wallet = OldWallet.objects.create(
            user_id=creator.pk,
            credits=100,
            referral_code="migcreator01",
        )

        platform_user, _created = OldUser.objects.get_or_create(
            username=SYSTEM_WALLET_USERNAME,
            defaults={"password": "!"},
        )

        platform, _created = OldWallet.objects.get_or_create(
            user_id=platform_user.pk,
            defaults={
                "credits": 0,
                "referral_code": "migplatform1",
            },
        )

        public_post = OldPost.objects.create(
            user_id=creator.pk,
            content="Historical public product",
            image="feed/historical.webp",
            is_public=True,
            is_paid=False,
            unlock_price=0,
        )

        private_premium = OldPost.objects.create(
            user_id=creator.pk,
            content="Historical private premium",
            image="feed/private-historical.webp",
            is_public=False,
            is_paid=True,
            unlock_price=100,
        )

        payment = OldTransaction.objects.create(
            sender_id=wallet.pk,
            receiver_id=platform.pk,
            amount=20,
            transaction_type="purchase",
            reference=f"alltags:post:{public_post.pk}",
        )

        OldWallet.objects.filter(
            pk=wallet.pk
        ).update(credits=80)

        platform_balance = platform.credits + 20

        OldWallet.objects.filter(
            pk=platform.pk
        ).update(credits=platform_balance)

        promotion = OldPromotion.objects.create(
            creator_id=creator.pk,
            post_id=public_post.pk,
            wallet_transaction_id=payment.pk,
            price_credits=20,
        )

        original_created_at = promotion.created_at

        executor = MigrationExecutor(connection)
        executor.migrate(new_target)

        new_apps = executor.loader.project_state(
            new_target
        ).apps

        NewPromotion = new_apps.get_model(
            "auctions", "AllTagsPromotion"
        )
        NewPost = new_apps.get_model(
            "auctions", "FeedPost"
        )
        NewWallet = new_apps.get_model(
            "auctions", "BidWallet"
        )
        NewTransaction = new_apps.get_model(
            "auctions", "WalletTransaction"
        )

        migrated = NewPromotion.objects.get(
            pk=promotion.pk
        )

        self.assertFalse(migrated.premium_at_purchase)
        self.assertEqual(migrated.creator_id, creator.pk)
        self.assertEqual(migrated.post_id, public_post.pk)
        self.assertEqual(
            migrated.wallet_transaction_id,
            payment.pk,
        )
        self.assertEqual(migrated.price_credits, 20)
        self.assertEqual(
            migrated.created_at,
            original_created_at,
        )

        historical = NewPost.objects.get(
            pk=private_premium.pk
        )

        self.assertFalse(historical.is_public)
        self.assertTrue(historical.is_paid)
        self.assertEqual(historical.unlock_price, 100)

        wallet = NewWallet.objects.get(pk=wallet.pk)
        platform = NewWallet.objects.get(pk=platform.pk)

        self.assertEqual(wallet.credits, 80)
        self.assertEqual(platform.credits, platform_balance)

        self.assertEqual(
            NewTransaction.objects.filter(
                pk=payment.pk
            ).count(),
            1,
        )

        self.assertEqual(
            NewPromotion.objects.filter(
                pk=promotion.pk
            ).count(),
            1,
        )
