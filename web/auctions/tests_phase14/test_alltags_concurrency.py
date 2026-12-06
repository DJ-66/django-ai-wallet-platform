from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import close_old_connections
from django.test import TransactionTestCase

from auctions.alltags_services import purchase_alltags_promotion
from auctions.models import (
    AllTagsPromotion,
    BidWallet,
    FeedPost,
    WalletTransaction,
)
from auctions.utils import get_system_wallet


class AllTagsConcurrencyTests(TransactionTestCase):

    def test_two_simultaneous_purchases_charge_once(self):
        creator = User.objects.create_user(
            username="ConcurrentAllTags",
            password="test-password",
        )

        wallet = BidWallet.objects.create(
            user=creator,
            credits=100,
        )

        platform = get_system_wallet()

        posts = [
            FeedPost.objects.create(
                user=creator,
                content=f"Concurrent image post {i}",
                image=f"feed/concurrent-{i}.webp",
                is_public=True,
                is_paid=False,
            )
            for i in range(2)
        ]

        barrier = Barrier(2)

        def attempt(post_id):
            close_old_connections()

            try:
                barrier.wait(timeout=10)

                post = FeedPost.objects.get(pk=post_id)
                user = User.objects.get(pk=creator.pk)

                purchase_alltags_promotion(
                    creator=user,
                    post=post,
                )

                return "SUCCESS"

            except ValidationError:
                return "REJECTED"

            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    attempt,
                    [post.pk for post in posts],
                )
            )

        wallet.refresh_from_db()
        platform.refresh_from_db()

        self.assertEqual(results.count("SUCCESS"), 1)
        self.assertEqual(results.count("REJECTED"), 1)

        self.assertEqual(wallet.credits, 80)
        self.assertEqual(platform.credits, 20)

        self.assertEqual(
            AllTagsPromotion.objects.count(),
            1,
        )

        self.assertEqual(
            WalletTransaction.objects.filter(
                reference__startswith="alltags:post:"
            ).count(),
            1,
        )


class PremiumAllTagsConcurrencyTests(TransactionTestCase):

    def run_premium_race(self, balance, same_post, successes):
        from django.db import connection, connections

        self.assertEqual(connection.vendor, "postgresql")

        creator = User.objects.create_user(
            username="PremiumConcurrentMerchant",
            password="test-password",
        )

        wallet = BidWallet.objects.create(
            user=creator,
            credits=balance,
        )

        platform = get_system_wallet()
        platform_before = platform.credits

        posts = [
            FeedPost.objects.create(
                user=creator,
                title=f"Premium product {i}",
                content="Synthetic commercial product",
                image=f"feed/premium-concurrent-{i}.webp",
                is_public=True,
                is_paid=True,
                unlock_price=100,
            )
            for i in range(1 if same_post else 2)
        ]

        post_ids = (
            [posts[0].pk, posts[0].pk]
            if same_post
            else [post.pk for post in posts]
        )

        barrier = Barrier(2)

        def attempt(post_id):
            close_old_connections()

            try:
                barrier.wait(timeout=10)

                user = User.objects.get(pk=creator.pk)
                post = FeedPost.objects.get(pk=post_id)

                purchase_alltags_promotion(
                    creator=user,
                    post=post,
                )

                return "SUCCESS"

            except ValidationError:
                return "REJECTED"

            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(attempt, post_ids)
            )

        self.assertEqual(
            results.count("SUCCESS"), successes
        )

        self.assertEqual(
            results.count("REJECTED"), 2 - successes
        )

        wallet.refresh_from_db()
        platform.refresh_from_db()

        self.assertEqual(
            wallet.credits,
            balance - successes * 20,
        )

        self.assertEqual(
            platform.credits,
            platform_before + successes * 20,
        )

        self.assertEqual(
            AllTagsPromotion.objects.filter(
                creator=creator,
                premium_at_purchase=True,
            ).count(),
            successes,
        )

        self.assertEqual(
            WalletTransaction.objects.filter(
                reference__startswith="alltags:post:",
                sender=wallet,
            ).count(),
            successes,
        )

    def test_distinct_premium_posts_both_charge(self):
        self.run_premium_race(
            balance=100,
            same_post=False,
            successes=2,
        )

    def test_same_premium_post_charges_once(self):
        self.run_premium_race(
            balance=100,
            same_post=True,
            successes=1,
        )

    def test_concurrent_premium_insufficient_balance(self):
        self.run_premium_race(
            balance=20,
            same_post=False,
            successes=1,
        )
