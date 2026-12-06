"""Permanent acceptance coverage for Ninja Commerce."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from auctions.models import (
    AllTagsPromotion,
    BidWallet,
    FeedPost,
    WalletTransaction,
)
from auctions.templatetags.pinterest_share import (
    pinterest_share_url,
)
from auctions.utils import get_system_wallet


class ExistingPostPromotionTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.creator = User.objects.create_user(
            username="ninja_creator",
            password="synthetic-test-password",
        )

        self.other = User.objects.create_user(
            username="ninja_visitor",
            password="synthetic-test-password",
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.creator,
        )

        self.wallet.credits = 100
        self.wallet.save(update_fields=["credits"])

        self.platform = get_system_wallet()

        self.platform_initial = self.platform.credits

        self.post = self.make_post()

        self.client.force_login(self.creator)

    def make_post(self, **overrides):
        values = {
            "user": self.creator,
            "title": "Historical digital product",
            "content": "Original product description",
            "is_paid": True,
            "is_public": True,
            "unlock_price": 250,
        }

        values.update(overrides)

        post = FeedPost.objects.create(**values)

        FeedPost.objects.filter(pk=post.pk).update(
            created_at=timezone.now() - timedelta(days=180)
        )

        post.refresh_from_db()

        return post

    def url(self, post=None):
        return reverse(
            "promote_existing_post",
            args=[(post or self.post).pk],
        )

    def promote(self, post=None):
        return self.client.post(
            self.url(post),
            {"confirm_alltags": "yes"},
        )

    def assert_balance(self, expected):
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, expected)

    def assert_not_promoted(self, post=None):
        post = post or self.post

        self.assertFalse(
            AllTagsPromotion.objects.filter(
                post=post,
            ).exists()
        )

        self.assertFalse(
            WalletTransaction.objects.filter(
                reference=f"alltags:post:{post.pk}",
            ).exists()
        )

    def test_historical_post_promoted_exactly_as_is(self):
        before = FeedPost.objects.filter(
            pk=self.post.pk,
        ).values().get()

        response = self.promote()

        self.assertEqual(response.status_code, 302)

        after = FeedPost.objects.filter(
            pk=self.post.pk,
        ).values().get()

        self.assertEqual(before, after)

        promotion = AllTagsPromotion.objects.get(
            post=self.post,
        )

        self.assertEqual(promotion.price_credits, 20)
        self.assertTrue(promotion.premium_at_purchase)
        self.assertEqual(promotion.creator_id, self.creator.pk)
        self.assertEqual(promotion.wallet_transaction.amount, 20)

        self.assert_balance(80)

        self.platform.refresh_from_db()

        self.assertEqual(
            self.platform.credits,
            self.platform_initial + 20,
        )

    def test_replayed_request_never_charges_twice(self):
        self.promote()
        self.promote()

        self.assertEqual(
            AllTagsPromotion.objects.filter(
                post=self.post,
            ).count(),
            1,
        )

        self.assertEqual(
            WalletTransaction.objects.filter(
                reference=f"alltags:post:{self.post.pk}",
            ).count(),
            1,
        )

        self.assert_balance(80)

    def test_missing_confirmation_is_nonbillable(self):
        response = self.client.post(self.url(), {})

        self.assertEqual(response.status_code, 400)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_get_cannot_purchase(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 405)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_other_user_cannot_promote(self):
        self.client.force_login(self.other)

        response = self.promote()

        self.assertEqual(response.status_code, 404)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_anonymous_cannot_promote(self):
        self.client.logout()

        response = self.promote()

        self.assertEqual(response.status_code, 302)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_missing_csrf_is_rejected(self):
        client = Client(enforce_csrf_checks=True)

        client.force_login(self.creator)

        response = client.post(
            self.url(),
            {"confirm_alltags": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_private_post_is_nonbillable(self):
        post = self.make_post(is_public=False)

        self.promote(post)

        self.assert_not_promoted(post)
        self.assert_balance(100)

    def test_deleted_post_is_nonbillable(self):
        FeedPost.objects.filter(pk=self.post.pk).update(
            deleted_at=timezone.now(),
        )

        response = self.promote()

        self.assertEqual(response.status_code, 404)
        self.assert_not_promoted()
        self.assert_balance(100)

    def test_insufficient_credits_is_nonbillable(self):
        self.wallet.credits = 19
        self.wallet.save(update_fields=["credits"])

        self.promote()

        self.assert_not_promoted()
        self.assert_balance(19)

    def test_distinct_premium_posts_can_both_be_promoted(self):
        second = self.make_post(title="Second product")

        self.promote()
        self.promote(second)

        self.assertEqual(
            AllTagsPromotion.objects.filter(
                creator=self.creator,
            ).count(),
            2,
        )

        self.assert_balance(60)

    def test_free_post_rolling_limit_is_preserved(self):
        first = self.make_post(
            is_paid=False,
            unlock_price=0,
        )

        second = self.make_post(
            is_paid=False,
            unlock_price=0,
        )

        self.promote(first)
        self.promote(second)

        self.assertTrue(
            AllTagsPromotion.objects.filter(
                post=first,
            ).exists()
        )

        self.assert_not_promoted(second)
        self.assert_balance(80)

    def test_premium_purchase_does_not_consume_free_allowance(self):
        free = self.make_post(
            is_paid=False,
            unlock_price=0,
        )

        self.promote()
        self.promote(free)

        self.assertEqual(
            AllTagsPromotion.objects.filter(
                creator=self.creator,
            ).count(),
            2,
        )

        self.assert_balance(60)


class PremiumPinterestTests(TestCase):

    def setUp(self):
        self.post = SimpleNamespace(
            pk=123,
            title="Premium eBook",
            display_title="Premium eBook",
            is_paid=True,
            is_public=True,
            deleted_at=None,
        )

        self.context = {
            "request": object(),
        }

        self.presentation = {
            "artwork_url": (
                "/media/feed/premium_covers/public-artwork.webp"
            ),
            "brand": "Test Author",
            "username": "test_author",
        }

    def share(self):
        with patch(
            "auctions.premium_covers.premium_cover_presentation",
            return_value=self.presentation,
        ):
            return pinterest_share_url(
                self.context,
                self.post,
            )

    def test_public_independent_cover_and_canonical_destination(self):
        url = self.share()

        parsed = urlsplit(url)

        self.assertEqual(
            parsed.netloc,
            "www.pinterest.com",
        )

        query = parse_qs(parsed.query)

        self.assertEqual(
            query["url"],
            [
                "https://fanz.to"
                + reverse("post_detail", args=[123])
            ],
        )

        self.assertEqual(
            query["media"],
            [
                "https://fanz.to/media/feed/"
                "premium_covers/public-artwork.webp"
            ],
        )

        self.assertIn(
            "Fanz.to/test_author",
            query["description"][0],
        )

    def test_private_premium_cannot_be_shared(self):
        self.post.is_public = False
        self.assertEqual(self.share(), "")

    def test_deleted_premium_cannot_be_shared(self):
        self.post.deleted_at = timezone.now()
        self.assertEqual(self.share(), "")

    def test_no_independent_cover_means_no_share(self):
        self.presentation = None
        self.assertEqual(self.share(), "")

    def test_original_media_path_is_rejected(self):
        self.presentation["artwork_url"] = (
            "/media/feed/original-product.pdf"
        )

        self.assertEqual(self.share(), "")

    def test_external_artwork_is_rejected(self):
        self.presentation["artwork_url"] = (
            "https://example.invalid/cover.webp"
        )

        self.assertEqual(self.share(), "")

    def test_encoded_path_traversal_is_rejected(self):
        self.presentation["artwork_url"] = (
            "/media/feed/premium_covers/"
            "%2e%2e/original-product.pdf"
        )

        self.assertEqual(self.share(), "")

    def test_missing_request_context_is_rejected(self):
        self.context = {}
        self.assertEqual(self.share(), "")


class AllTagsDatabaseCompatibilityTests(TestCase):

    def test_classification_has_persistent_database_default(self):
        self.assertEqual(connection.vendor, "postgresql")

        table = AllTagsPromotion._meta.db_table

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT column_default, is_nullable
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = %s
                  AND column_name = 'premium_at_purchase'
                """,
                [table],
            )

            result = cursor.fetchone()

        self.assertIsNotNone(result)

        default, nullable = result

        self.assertIsNotNone(default)
        self.assertIn("false", default.lower())
        self.assertEqual(nullable, "NO")


class StorefrontRenderingTests(TestCase):

    def setUp(self):
        from auctions.models import (
            Hashtag,
            PremiumPostCover,
        )

        User = get_user_model()

        self.creator = User.objects.create_user(
            username="storefront_author",
            password="synthetic-test-only",
        )

        self.customer = User.objects.create_user(
            username="storefront_customer",
            password="synthetic-test-only",
        )

        self.post = FeedPost.objects.create(
            user=self.creator,
            title="Unique Ninja Product Title",
            content="Unique Ninja Product Description",
            image="feed/private-original-product.webp",
            is_paid=True,
            is_public=True,
            unlock_price=250,
        )

        self.tag = Hashtag.objects.create(
            name="ninjastorefront",
        )

        self.post.hashtags.add(self.tag)

        self.cover = PremiumPostCover.objects.create(
            post=self.post,
            artwork="feed/premium_covers/ninja-public-cover.webp",
        )

        self.client.force_login(self.customer)
        from django.conf import settings
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.client.defaults['HTTP_ACCEPT_LANGUAGE'] = 'en'


    def detail_url(self):
        return reverse(
            "post_detail",
            args=[self.post.pk],
        )

    def hashtag_url(self):
        return reverse(
            "hashtag_feed",
            args=[self.tag.name],
        )

    def profile_url(self):
        return reverse(
            "public_profile_root",
            args=[self.creator.username],
        )

    def assert_storefront_order(self, response):
        self.assertEqual(response.status_code, 200)

        html = response.content.decode()

        title = html.index(
            "Unique Ninja Product Title"
        )

        artwork = html.index(
            "ninja-public-cover.webp",
            title,
        )

        description = html.index(
            "Unique Ninja Product Description",
            artwork,
        )

        import re
        from django.utils.html import strip_tags

        purchase = html.find(
            "Buy Now!",
            description,
        )

        if purchase == -1:
            print(
                "RENDER_LANGUAGE="
                + str(response.headers.get("Content-Language")),
                flush=True,
            )

            print(
                f"TITLE_POSITION={title}",
                flush=True,
            )

            print(
                f"ARTWORK_POSITION={artwork}",
                flush=True,
            )

            print(
                f"DESCRIPTION_POSITION={description}",
                flush=True,
            )

            for text in (
                "Buy Now!",
                "¡Comprar ahora!",
                "Comprar agora!",
                "Unlock Post",
                "250 CR",
            ):
                positions = [
                    match.start()
                    for match in re.finditer(
                        re.escape(text),
                        html,
                    )
                ]

                print(
                    f"TEXT_POSITIONS={text}:{positions}",
                    flush=True,
                )

            for match in re.finditer(
                r"<button\b[^>]*>.*?</button>",
                html,
                re.S | re.I,
            ):
                label = " ".join(
                    strip_tags(match.group()).split()
                )

                if any(
                    word in label.lower()
                    for word in (
                        "buy",
                        "comprar",
                        "unlock",
                        "desbloquear",
                    )
                ):
                    print(
                        f"RENDERED_BUTTON={match.start()}:{label}",
                        flush=True,
                    )

            self.fail(
                "English purchase CTA missing after description"
            )

        self.assertLess(title, artwork)
        self.assertLess(artwork, description)
        self.assertLess(description, purchase)

        self.assertContains(response, "250 CR")

        self.assertNotContains(
            response,
            "private-original-product.webp",
        )

        self.assertContains(
            response,
            "www.pinterest.com/pin/create/button/",
        )

    def test_direct_product_storefront_order(self):
        self.assert_storefront_order(
            self.client.get(
                self.detail_url(),
                {"lang": "en"},
            )
        )

    def test_organic_hashtag_product_storefront_order(self):
        self.assertFalse(
            AllTagsPromotion.objects.filter(
                post=self.post,
            ).exists()
        )

        self.assert_storefront_order(
            self.client.get(
                self.hashtag_url(),
                {"lang": "en"},
            )
        )

    def test_regular_profile_product_storefront_order(self):
        self.assert_storefront_order(
            self.client.get(
                self.profile_url(),
                {"lang": "en"},
            )
        )

    def test_pinned_profile_product_storefront_order(self):
        self.post.is_pinned = True

        self.post.save(
            update_fields=["is_pinned"],
        )

        self.assert_storefront_order(
            self.client.get(
                self.profile_url(),
                {"lang": "en"},
            )
        )

    def test_owner_sees_promotion_control(self):
        self.client.force_login(self.creator)

        response = self.client.get(
            self.profile_url(),
            {"lang": "en"},
        )

        self.assertContains(
            response,
            "#allTags (20 CR)",
        )

        self.assertContains(
            response,
            reverse(
                "promote_existing_post",
                args=[self.post.pk],
            ),
        )

    def test_customer_does_not_see_promotion_control(self):
        response = self.client.get(
            self.profile_url(),
            {"lang": "en"},
        )

        self.assertNotContains(
            response,
            reverse(
                "promote_existing_post",
                args=[self.post.pk],
            ),
        )

    def test_premium_editor_omits_legacy_image_field(self):
        self.client.force_login(self.creator)

        response = self.client.get(
            reverse(
                "translate_post",
                args=[self.post.pk],
            ),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)

        self.assertNotContains(
            response,
            'name="image"',
        )

        self.assertContains(
            response,
            "premium_cover_action",
        )

    def test_purchase_confirmations_are_localized(self):
        from django.utils.translation import (
            gettext,
            override,
        )

        cases = {
            "en": "Buy this product for 250 CR?",
            "es": "¿Comprar este producto por 250 CR?",
            "pt": "Comprar este produto por 250 CR?",
        }

        for lang, expected in cases.items():
            with self.subTest(language=lang):
                with override(lang):
                    actual = gettext(
                        "Buy this product for %(price)s CR?"
                    ) % {"price": 250}

                    self.assertEqual(actual, expected)
