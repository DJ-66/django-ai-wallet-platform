from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from .feed_submission_fingerprint import fingerprint_feed_submission
from .forms import FeedPostForm
from .models import FeedPost
from .views import visible_posts_for_viewer


class ProfileVisibilityV1Tests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.owner = User.objects.create_user(
            username="profileowner"
        )

        self.visitor = User.objects.create_user(
            username="profilevisitor"
        )

        self.private = FeedPost.objects.create(
            user=self.owner,
            content="Historical private post",
            is_public=False,
        )

        self.profile = FeedPost.objects.create(
            user=self.owner,
            content="Profile-only post",
            is_public=False,
            profile_only=True,
            is_pinned=True,
        )

        self.public = FeedPost.objects.create(
            user=self.owner,
            content="Public community post",
            is_public=True,
        )

    def visible_ids(self, viewer):
        return set(
            visible_posts_for_viewer(
                FeedPost.objects.all(), viewer
            ).values_list("pk", flat=True)
        )

    def test_profile_only_visible_to_every_profile_visitor(self):
        for viewer in (AnonymousUser(), self.visitor):
            ids = self.visible_ids(viewer)

            self.assertIn(self.profile.pk, ids)
            self.assertIn(self.public.pk, ids)
            self.assertNotIn(self.private.pk, ids)

    def test_historical_private_content_preserved(self):
        self.assertIn(
            self.private.pk,
            self.visible_ids(self.owner),
        )

        self.assertNotIn(
            self.private.pk,
            self.visible_ids(self.visitor),
        )

    def test_profile_only_not_in_community_and_deleted_hidden(self):
        self.assertFalse(
            FeedPost.objects.filter(
                pk=self.profile.pk,
                is_public=True,
                is_paid=False,
            ).exists()
        )

        self.profile.deleted_at = timezone.now()
        self.profile.save(update_fields=["deleted_at"])

        self.assertNotIn(
            self.profile.pk,
            self.visible_ids(AnonymousUser()),
        )

    def test_existing_private_post_can_be_shown_on_profile(self):
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse(
                "set_profile_post_visibility",
                args=[self.private.pk],
            ),
            {"visibility": "profile"},
        )

        self.assertEqual(response.status_code, 302)
        self.private.refresh_from_db()

        self.assertTrue(self.private.profile_only)
        self.assertFalse(self.private.is_public)

    def test_foreign_user_cannot_change_visibility(self):
        self.client.force_login(self.visitor)

        response = self.client.post(
            reverse(
                "set_profile_post_visibility",
                args=[self.private.pk],
            ),
            {"visibility": "profile"},
        )

        self.assertEqual(response.status_code, 404)

    def test_unticked_new_composer_post_is_profile_only(self):
        form = FeedPostForm(data={
            "title": "Profile news",
            "content": "Profile update",
            "media_type": "image",
            "unlock_price": "0",
            "profile_visibility_version": "1",
        })

        self.assertTrue(form.is_valid(), form.errors)

        post = form.save(commit=False)

        self.assertTrue(post.profile_only)
        self.assertFalse(post.is_public)

    def test_legacy_unticked_submission_remains_private(self):
        form = FeedPostForm(data={
            "title": "Legacy post",
            "content": "Private content",
            "media_type": "image",
            "unlock_price": "0",
        })

        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(
            form.save(commit=False).profile_only
        )

    def test_paid_visibility_unchanged(self):
        paid = FeedPost.objects.create(
            user=self.owner,
            content="Existing locked post",
            is_public=False,
            is_paid=True,
            unlock_price=25,
        )

        self.assertIn(
            paid.pk,
            self.visible_ids(self.visitor),
        )

        self.assertFalse(paid.profile_only)
        self.assertEqual(paid.unlock_price, 25)

    def test_new_visibility_bound_to_submission_fingerprint(self):
        legacy = QueryDict("content=example")

        modern = QueryDict(
            "content=example&profile_visibility_version=1"
        )

        files = MultiValueDict()

        self.assertNotEqual(
            fingerprint_feed_submission(legacy, files),
            fingerprint_feed_submission(modern, files),
        )

    def test_actual_profile_and_community_http_visibility(self):
        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertContains(response, "Profile-only post")
        self.assertContains(response, "Public community post")
        self.assertNotContains(response, "Historical private post")

        self.client.force_login(self.visitor)

        community = self.client.get(reverse("feed_home"))

        self.assertContains(community, "Public community post")
        self.assertNotContains(community, "Profile-only post")
        self.assertNotContains(community, "Historical private post")

        self.assertContains(
            community,
            "Private / Super Fanz Only",
        )

    def test_existing_worker_insert_without_new_field(self):
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO auctions_feedpost (
                    user_id,
                    title,
                    content,
                    image,
                    is_pinned,
                    is_public,
                    is_paid,
                    unlock_price,
                    created_at,
                    deleted_at
                )
                VALUES (
                    %s, %s, %s, NULL,
                    FALSE, TRUE, FALSE, 0, %s, NULL
                )
                RETURNING profile_only
                """,
                [
                    self.owner.pk,
                    "Legacy worker post",
                    "Existing worker compatibility",
                    timezone.now(),
                ],
            )

            self.assertEqual(cursor.fetchone(), (False,))

    def test_owner_can_make_existing_free_post_public(self):
        self.client.force_login(self.owner)

        profile_url = reverse(
            "public_profile_root",
            kwargs={"username": self.owner.username},
        )

        self.assertContains(
            self.client.get(profile_url),
            "Make Public",
        )

        for post in (self.profile, self.private):
            original_pin = post.is_pinned

            response = self.client.post(
                reverse(
                    "set_profile_post_visibility",
                    args=[post.pk],
                ),
                {"visibility": "public"},
            )

            self.assertEqual(response.status_code, 302)

            post.refresh_from_db()

            self.assertTrue(post.is_public)
            self.assertFalse(post.profile_only)
            self.assertFalse(post.is_paid)
            self.assertEqual(post.is_pinned, original_pin)

        self.client.force_login(self.visitor)

        response = self.client.get(reverse("feed_home"))

        self.assertContains(response, "Profile-only post")
        self.assertContains(response, "Historical private post")

    def test_make_public_preserves_authorization_guards(self):
        self.client.force_login(self.visitor)

        url = reverse(
            "set_profile_post_visibility",
            args=[self.profile.pk],
        )

        self.assertEqual(
            self.client.post(
                url, {"visibility": "public"},
            ).status_code,
            404,
        )

        self.client.force_login(self.owner)

        self.assertEqual(
            self.client.get(url).status_code,
            405,
        )

        paid = FeedPost.objects.create(
            user=self.owner,
            content="Locked content",
            is_public=False,
            is_paid=True,
            unlock_price=25,
        )

        self.assertEqual(
            self.client.post(
                reverse(
                    "set_profile_post_visibility",
                    args=[paid.pk],
                ),
                {"visibility": "public"},
            ).status_code,
            404,
        )

        paid.refresh_from_db()

        self.assertFalse(paid.is_public)
        self.assertTrue(paid.is_paid)
        self.assertEqual(paid.unlock_price, 25)

        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_public)
        self.assertTrue(self.profile.profile_only)

    def test_composer_options_in_expected_order(self):
        self.client.force_login(self.owner)

        response = self.client.get(reverse("feed_home"))
        self.assertEqual(response.status_code, 200)

        html = response.content.decode()

        public = 'class="feed-access-option feed-public-option"'
        paid = 'class="feed-access-option feed-premium-option"'
        super_fanz = 'class="feed-super-fanz-row"'

        for marker in (public, paid, super_fanz):
            self.assertContains(response, marker, count=1)

        self.assertLess(
            html.index(public),
            html.index(paid),
        )

        self.assertLess(
            html.index(paid),
            html.index(super_fanz),
        )

    def test_image_before_caption_on_community_and_profile(self):
        for post, name in (
            (self.public, "regular"),
            (self.profile, "featured"),
        ):
            post.title = f"UX {name} title"
            post.content = f"UX {name} caption"
            post.image = f"feed/ux-{name}-photo.jpg"
            post.save(update_fields=[
                "title", "content", "image",
            ])

        def assert_order(html, name):
            title = html.index(f"UX {name} title")
            media = html.index(
                f"ux-{name}-photo.jpg", title,
            )
            caption = html.index(
                f"UX {name} caption", title,
            )

            self.assertLess(title, media)
            self.assertLess(media, caption)

        self.client.force_login(self.visitor)

        community = self.client.get(reverse("feed_home"))

        self.assertEqual(community.status_code, 200)

        assert_order(
            community.content.decode(),
            "regular",
        )

        profile = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertEqual(profile.status_code, 200)

        html = profile.content.decode()

        assert_order(html, "regular")
        assert_order(html, "featured")
