"""Regression coverage for WP11S.1 post authorization."""

from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import TestCase, RequestFactory

from auctions.models import (
    FeedPost,
    UserProfile,
    PostLike,
    PostComment,
    Notification,
)
from auctions import views


class PrivatePostAuthorizationTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()

        cls.owner = User.objects.create_user(
            username="auth_owner"
        )

        cls.visitor = User.objects.create_user(
            username="auth_visitor"
        )

        cls.policy_user = User.objects.create_user(
            username="PrivacyPolicy"
        )

        profile, _ = UserProfile.objects.get_or_create(
            user=cls.policy_user
        )

        profile.is_platform_account = True
        profile.save(
            update_fields=["is_platform_account"]
        )

        cls.public = FeedPost.objects.create(
            user=cls.owner,
            title="Public fixture",
            content="Public content",
            is_public=True,
            is_paid=False,
        )

        cls.private = FeedPost.objects.create(
            user=cls.owner,
            title="Private fixture",
            content="Restricted content",
            is_public=False,
            is_paid=False,
        )

        cls.premium = FeedPost.objects.create(
            user=cls.owner,
            title="Premium fixture",
            content="Premium content",
            is_public=False,
            is_paid=True,
        )

        cls.policy = FeedPost.objects.create(
            pk=1192,
            user=cls.policy_user,
            title="Official policy fixture",
            content="Official policy",
            is_public=False,
            is_paid=False,
        )

        cls.unrelated_policy = FeedPost.objects.create(
            pk=2201,
            user=cls.policy_user,
            title="Unrelated private fixture",
            content="Restricted platform content",
            is_public=False,
            is_paid=False,
        )

        cls.deleted = FeedPost.objects.create(
            pk=2202,
            user=cls.owner,
            title="Deleted fixture",
            content="Deleted content",
            is_public=True,
            is_paid=False,
        )

        from django.utils import timezone

        FeedPost.objects.filter(
            pk=cls.deleted.pk
        ).update(
            deleted_at=timezone.now()
        )

    def visible(
        self,
        post,
        viewer,
        policy=False,
    ):
        return views.visible_posts_for_viewer(
            FeedPost.objects.filter(pk=post.pk),
            viewer,
            include_official_policy=policy,
        ).exists()

    def request(self, viewer, method="GET"):
        factory = RequestFactory()

        if method == "POST":
            request = factory.post(
                "/",
                {"content": "Authorization test"},
            )
        else:
            request = factory.get("/")

        request.user = viewer

        return request

    def test_01_anonymous_public(self):
        self.assertTrue(
            self.visible(self.public, AnonymousUser())
        )

    def test_02_anonymous_private(self):
        self.assertFalse(
            self.visible(self.private, AnonymousUser())
        )

    def test_03_visitor_private(self):
        self.assertFalse(
            self.visible(self.private, self.visitor)
        )

    def test_04_owner_private(self):
        self.assertTrue(
            self.visible(self.private, self.owner)
        )

    def test_05_premium_offer(self):
        self.assertTrue(
            self.visible(self.premium, self.visitor)
        )

    def test_06_official_policy(self):
        self.assertTrue(
            self.visible(
                self.policy, AnonymousUser(), True
            )
        )

    def test_07_policy_not_general_exception(self):
        self.assertFalse(
            self.visible(
                self.unrelated_policy,
                AnonymousUser(),
                True,
            )
        )

    def test_08_platform_flag_required(self):
        UserProfile.objects.filter(
            user=self.policy_user
        ).update(is_platform_account=False)

        self.assertFalse(
            self.visible(
                self.policy, AnonymousUser(), True
            )
        )

    def test_09_account_identity_required(self):
        FeedPost.objects.filter(
            pk=self.policy.pk
        ).update(user=self.owner)

        self.assertFalse(
            self.visible(
                self.policy, AnonymousUser(), True
            )
        )

    def test_10_policy_engagement_exception_disabled(self):
        self.assertFalse(
            self.visible(self.policy, self.visitor)
        )

    def test_11_deleted_public(self):
        self.assertFalse(
            self.visible(self.deleted, AnonymousUser())
        )

    def test_12_deleted_owner(self):
        self.assertFalse(
            self.visible(self.deleted, self.owner)
        )

    def test_13_direct_anonymous_denied(self):
        with self.assertRaises(Http404):
            views.post_detail(
                self.request(AnonymousUser()),
                self.private.pk,
            )

    def test_14_direct_visitor_denied(self):
        with self.assertRaises(Http404):
            views.post_detail(
                self.request(self.visitor),
                self.private.pk,
            )

    def test_15_unauthorized_like_no_side_effects(self):
        before = (
            PostLike.objects.count(),
            Notification.objects.count(),
        )

        with patch(
            "auctions.views.send_auto_thank_you_dm"
        ) as dm:
            with self.assertRaises(Http404):
                views.toggle_post_like(
                    self.request(self.visitor, "POST"),
                    self.private.pk,
                )

            dm.assert_not_called()

        self.assertEqual(
            before,
            (
                PostLike.objects.count(),
                Notification.objects.count(),
            ),
        )

    def test_16_unauthorized_comment_no_side_effects(self):
        before = (
            PostComment.objects.count(),
            Notification.objects.count(),
        )

        with self.assertRaises(Http404):
            views.add_post_comment(
                self.request(self.visitor, "POST"),
                self.private.pk,
            )

        self.assertEqual(
            before,
            (
                PostComment.objects.count(),
                Notification.objects.count(),
            ),
        )



    def assert_unlock_denied_without_side_effects(self, post):
        from auctions.models import (
            BidWallet,
            PostUnlock,
            WalletTransaction,
        )

        def snapshot():
            return (
                list(
                    BidWallet.objects.order_by("pk")
                    .values_list("pk", "credits")
                ),
                PostUnlock.objects.count(),
                WalletTransaction.objects.count(),
                Notification.objects.count(),
            )

        before = snapshot()

        with patch(
            "auctions.views.send_auto_thank_you_dm"
        ) as dm, patch(
            "auctions.views.touch_ai_creator_memory"
        ) as memory, patch(
            "auctions.views.get_system_wallet"
        ) as system_wallet:

            with self.assertRaises(Http404):
                views.unlock_feed_post(
                    self.request(self.visitor, "POST"),
                    post.pk,
                )

            dm.assert_not_called()
            memory.assert_not_called()
            system_wallet.assert_not_called()

        self.assertEqual(before, snapshot())

    def test_17_private_unlock_denied(self):
        self.assert_unlock_denied_without_side_effects(
            self.private
        )

    def test_18_deleted_unlock_denied(self):
        self.assert_unlock_denied_without_side_effects(
            self.deleted
        )

    def test_19_policy_unlock_denied(self):
        self.assert_unlock_denied_without_side_effects(
            self.policy
        )

    def test_20_unrelated_platform_unlock_denied(self):
        self.assert_unlock_denied_without_side_effects(
            self.unrelated_policy
        )

    def test_21_deleted_premium_unlock_denied(self):
        from django.utils import timezone

        FeedPost.objects.filter(
            pk=self.premium.pk
        ).update(
            deleted_at=timezone.now()
        )

        self.assert_unlock_denied_without_side_effects(
            self.premium
        )

    def test_22_public_paid_offer_visibility(self):
        FeedPost.objects.filter(
            pk=self.premium.pk
        ).update(is_public=True)

        self.assertTrue(
            self.visible(self.premium, self.visitor)
        )

    def test_23_deleted_paid_offer_hidden(self):
        from django.utils import timezone

        FeedPost.objects.filter(
            pk=self.premium.pk
        ).update(
            deleted_at=timezone.now()
        )

        for viewer in (
            self.owner,
            self.visitor,
            AnonymousUser(),
        ):
            self.assertFalse(
                self.visible(self.premium, viewer)
            )



    def test_24_search_public_free_active_only(self):
        from auctions.fanz_search import _search_posts
        from django.utils import timezone

        fixtures = [
            ("publicfree", True, False, False),
            ("privatefree", False, False, False),
            ("publicpaid", True, True, False),
            ("privatepaid", False, True, False),
            ("deletedpublic", True, False, True),
            ("deletedpaid", True, True, True),
        ]

        expected = []

        for suffix, public, paid, deleted in fixtures:
            title = "wp11s1searchprobe " + suffix

            post = FeedPost.objects.create(
                user=self.owner,
                title=title,
                content="Authorization search fixture",
                is_public=public,
                is_paid=paid,
            )

            if deleted:
                FeedPost.objects.filter(pk=post.pk).update(
                    deleted_at=timezone.now()
                )

            if public and not paid and not deleted:
                expected.append(title)

        results = _search_posts("wp11s1searchprobe", 50)

        self.assertEqual(len(results), 1)
        self.assertEqual(
            [result["title"] for result in results],
            expected,
        )



    def detail_url(self, post):
        from django.urls import reverse

        return reverse(
            "post_detail",
            kwargs={"post_id": post.pk},
        )

    def profile_url(self, user):
        return f"/{user.username}/"


    def assert_http_denied(self, response, post):
        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            response["Location"],
            "https://fanz.to/auctions/tag/404/",
        )

        self.assertNotIn(
            post.content,
            response.content.decode("utf-8"),
        )

        from django.test import override_settings

        middleware = [
            entry for entry in settings.MIDDLEWARE
            if entry != (
                "core.fanz_404_redirect."
                "Fanz404RedirectMiddleware"
            )
        ]

        self.assertEqual(
            len(middleware),
            len(settings.MIDDLEWARE) - 1,
        )

        with override_settings(MIDDLEWARE=middleware):
            from django.test import Client

            raw_client = Client()

            viewer = response.wsgi_request.user

            if viewer.is_authenticated:
                raw_client.force_login(viewer)

            raw = raw_client.get(
                self.detail_url(post),
                follow=False,
            )

            self.assertEqual(raw.status_code, 404)

            self.assertNotIn(
                post.content,
                raw.content.decode("utf-8"),
            )

    def test_25_anonymous_profile_visibility(self):
        response = self.client.get(
            self.profile_url(self.owner),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.public.content)
        self.assertNotContains(response, self.private.content)
        self.assertNotContains(response, self.deleted.content)

    def test_26_visitor_profile_visibility(self):
        self.client.force_login(self.visitor)

        response = self.client.get(
            self.profile_url(self.owner),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.public.content)
        self.assertNotContains(response, self.private.content)
        self.assertNotContains(response, self.deleted.content)

    def test_27_owner_profile_visibility(self):
        self.client.force_login(self.owner)

        response = self.client.get(
            self.profile_url(self.owner),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.public.content)
        self.assertContains(response, self.private.content)
        self.assertNotContains(response, self.deleted.content)

    def test_28_anonymous_detail_visibility(self):
        for post, expected in (
            (self.public, 200),
            (self.private, 404),
            (self.deleted, 404),
        ):
            with self.subTest(post=post.pk):
                response = self.client.get(
                    self.detail_url(post),
                    {"lang": "en"},
                )

                if expected == 404:
                    self.assert_http_denied(response, post)
                else:
                    self.assertEqual(
                        response.status_code, expected
                    )

    def test_29_visitor_detail_visibility(self):
        self.client.force_login(self.visitor)

        for post, expected in (
            (self.public, 200),
            (self.private, 404),
            (self.deleted, 404),
        ):
            with self.subTest(post=post.pk):
                response = self.client.get(
                    self.detail_url(post),
                    {"lang": "en"},
                )

                if expected == 404:
                    self.assert_http_denied(response, post)
                else:
                    self.assertEqual(
                        response.status_code, expected
                    )

    def test_30_owner_detail_visibility(self):
        self.client.force_login(self.owner)

        response = self.client.get(
            self.detail_url(self.private),
            {"lang": "en"},
        )

        self.assertContains(response, self.private.content)

        response = self.client.get(
            self.detail_url(self.deleted)
        )

        self.assert_http_denied(response, self.deleted)

    def test_31_official_policy_http_exception(self):
        response = self.client.get(
            self.detail_url(self.policy),
            {"lang": "en"},
        )

        self.assertContains(response, self.policy.content)

        response = self.client.get(
            self.detail_url(self.unrelated_policy)
        )

        self.assert_http_denied(response, self.unrelated_policy)

    def test_32_official_policy_profile_exception(self):
        response = self.client.get(
            self.profile_url(self.policy_user),
            {"lang": "en"},
        )

        self.assertContains(response, self.policy.content)
        self.assertNotContains(
            response, self.unrelated_policy.content
        )

    def test_33_premium_existing_entitlement(self):
        from auctions.models import PostUnlock

        self.client.force_login(self.visitor)

        FeedPost.objects.filter(
            pk=self.premium.pk
        ).update(unlock_price=10)

        response = self.client.get(
            self.detail_url(self.premium)
        )

        self.assertEqual(response.status_code, 200)

        self.assertNotIn(
            self.premium.pk,
            response.context["unlocked_post_ids"],
        )

        PostUnlock.objects.create(
            post=self.premium,
            user=self.visitor,
            price_paid=10,
        )

        response = self.client.get(
            self.detail_url(self.premium)
        )

        self.assertEqual(response.status_code, 200)

        self.assertIn(
            self.premium.pk,
            response.context["unlocked_post_ids"],
        )

    def test_34_discovery_recent_posts_visibility(self):
        from django.urls import reverse

        FeedPost.objects.filter(
            pk=self.premium.pk
        ).update(is_public=True)

        response = self.client.get(
            reverse("discovery_hub"),
            {"lang": "en"},
            HTTP_ACCEPT_LANGUAGE="en",
        )

        self.assertEqual(response.status_code, 200)

        ids = {
            post.pk
            for post in response.context["recent_posts"]
        }

        self.assertIn(self.public.pk, ids)
        self.assertContains(response, self.public.content)

        for heading in (
            "Discover FANZ",
            "Explore Discovery Hubs",
            "Trending Hashtags",
            "Recent Posts",
            "Newest Hashtags",
            "Discover Creators",
        ):
            self.assertContains(response, heading)


        for post in (
            self.private,
            self.premium,
            self.deleted,
            self.policy,
            self.unrelated_policy,
        ):
            self.assertNotIn(post.pk, ids)
            self.assertNotContains(response, post.content)


    def test_35_dj_pinned_visibility(self):
        from datetime import timedelta
        from django.utils import timezone
        from django.urls import reverse
        from auctions.models import FeedPostMedia

        User = get_user_model()

        dj = User.objects.create_user(username="DJ")

        fixtures = (
            ("publicfree", True, False, False),
            ("privatefree", False, False, False),
            ("publicpaid", True, True, False),
            ("privatepaid", False, True, False),
            ("deletedpublic", True, False, True),
        )

        for suffix, public, paid, deleted in fixtures:
            marker = "wp11s1djpin_" + suffix

            post = FeedPost.objects.create(
                user=dj,
                title=marker,
                content=marker,
                is_public=public,
                is_paid=paid,
                is_pinned=True,
            )

            FeedPostMedia.objects.create(
                post=post,
                file=f"feed/media/{marker}.webp",
                media_type="image",
                is_active=True,
            )

            updates = {
                "created_at": timezone.now()
                    - timedelta(days=5)
            }

            if deleted:
                updates["deleted_at"] = timezone.now()

            FeedPost.objects.filter(
                pk=post.pk
            ).update(**updates)

        response = self.client.get(
            reverse("feed_home"),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)

        self.assertContains(
            response, "wp11s1djpin_publicfree"
        )

        for suffix, public, paid, deleted in fixtures:
            if not (public and not paid and not deleted):
                self.assertNotContains(
                    response,
                    "wp11s1djpin_" + suffix,
                )
