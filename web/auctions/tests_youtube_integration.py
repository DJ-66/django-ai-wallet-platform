from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from auctions.models import (
    FeedPost,
    FeedPostTranslation,
    FounderAccount,
    Hashtag,
)

VIDEO = "https://www.youtube.com/watch?v=L2x5Z4zvroE"
PLAYLIST = (
    "https://www.youtube.com/playlist"
    "?list=PL1234567890abcdefghijk"
)


class YouTubeIntegrationTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.creator = User.objects.create_user(
            username="KYRA"
        )

        self.viewer = User.objects.create_user(
            username="youtube_viewer"
        )

        self.tag = Hashtag.objects.create(
            name="wp051youtubecheck"
        )

        self.video = self.make_post(
            "WP051VideoMarker", VIDEO
        )

        self.playlist = self.make_post(
            "WP051PlaylistMarker", PLAYLIST
        )

        self.ordinary = self.make_post(
            "WP051OrdinaryMarker",
            "Ordinary community content",
        )

    def make_post(self, title, content, **kwargs):
        post = FeedPost.objects.create(
            user=self.creator,
            title=title,
            content=content,
            **{
                "is_public": True,
                "is_paid": False,
                **kwargs,
            },
        )

        post.hashtags.add(self.tag)

        return post

    def assign_founder(self):
        return FounderAccount.objects.create(
            handle="KYRA",
            current_account=self.creator,
            owner_root=self.creator,
            status=FounderAccount.STATUS_OWNED,
        )

    def profile(self, language="en"):
        return self.client.get(
            reverse(
                "public_profile_root",
                args=[self.creator.username],
            ),
            {"lang": language},
            follow=True,
        )

    def pin_video(self):
        self.video.is_pinned = True
        self.video.save(update_fields=["is_pinned"])

    def test_community_excludes_youtube_posts(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                response = self.client.get(
                    reverse("feed_home"),
                    {"lang": language},
                )

                self.assertContains(
                    response, "WP051OrdinaryMarker"
                )

                self.assertNotContains(
                    response, "WP051VideoMarker"
                )

                self.assertNotContains(
                    response, "WP051PlaylistMarker"
                )

    def test_community_exclusion_uses_original_content(self):
        FeedPostTranslation.objects.create(
            post=self.video,
            language="es",
            title="WP051TranslatedVideoMarker",
            content="Translated caption without URL",
        )

        response = self.client.get(
            reverse("feed_home"),
            {"lang": "es"},
        )

        self.assertNotContains(
            response, "WP051TranslatedVideoMarker"
        )

        self.assertNotContains(
            response, "WP051VideoMarker"
        )

    def test_hashtag_discovery_preserved(self):
        response = self.client.get(
            reverse(
                "hashtag_feed",
                args=[self.tag.name],
            )
        )

        self.assertContains(
            response, "WP051VideoMarker"
        )

        self.assertContains(
            response, "WP051PlaylistMarker"
        )

        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed/',
        )

    def test_profile_and_post_detail(self):
        response = self.profile()

        self.assertContains(
            response, "WP051VideoMarker"
        )

        self.assertContains(
            response, "WP051PlaylistMarker"
        )

        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed/',
        )

        response = self.client.get(
            reverse(
                "post_detail",
                args=[self.video.pk],
            )
        )

        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed/',
        )

    def test_short_username_without_founder_property(self):
        self.pin_video()

        response = self.profile()

        self.assertNotContains(
            response,
            'id="founder-youtube-showcase"',
        )

    def test_real_founder_showcase(self):
        self.assign_founder()
        self.pin_video()

        response = self.profile()

        self.assertContains(
            response,
            'id="founder-youtube-showcase"',
            count=1,
        )

        self.assertContains(
            response,
            f'id="post-{self.video.pk}"',
            count=1,
        )

        self.assertEqual(
            response.context["founder_showcase_post"].pk,
            self.video.pk,
        )

        html = response.content.decode()

        showcase = html.split(
            'id="founder-youtube-showcase"', 1
        )[1].split("</section>", 1)[0]

        for token in (
            "ajax-like-btn",
            "share-post-btn",
            "telegram-share-btn",
            "post-comments-section",
        ):
            self.assertIn(token, showcase)

    def test_owner_can_manage_showcase(self):
        self.assign_founder()
        self.pin_video()

        self.client.force_login(self.creator)

        response = self.profile()

        self.assertContains(
            response,
            reverse(
                "toggle_pin_post",
                args=[self.video.pk],
            ),
        )

    def test_viewer_has_no_showcase_owner_controls(self):
        self.assign_founder()
        self.pin_video()

        self.client.force_login(self.viewer)

        response = self.profile()

        self.assertContains(
            response,
            'id="founder-youtube-showcase"',
        )

        self.assertNotContains(
            response,
            reverse(
                "toggle_pin_post",
                args=[self.video.pk],
            ),
        )

        self.assertContains(
            response,
            reverse(
                "add_post_comment",
                args=[self.video.pk],
            ),
        )

    def test_ineligible_showcase_posts(self):
        self.assign_founder()

        for fields in (
            {"is_public": False},
            {"is_paid": True},
            {"is_pinned": False},
            {"deleted_at": timezone.now()},
        ):
            with self.subTest(fields=fields):

                FeedPost.all_objects.filter(
                    pk=self.video.pk
                ).update(
                    **{
                        "is_public": True,
                        "is_paid": False,
                        "is_pinned": True,
                        "deleted_at": None,
                        **fields,
                    }
                )

                response = self.profile()

                self.assertNotContains(
                    response,
                    'id="founder-youtube-showcase"',
                )

    def test_founder_property_status_required(self):
        founder = self.assign_founder()
        self.pin_video()

        founder.status = FounderAccount.STATUS_AVAILABLE
        founder.save(update_fields=["status"])

        response = self.profile()

        self.assertNotContains(
            response,
            'id="founder-youtube-showcase"',
        )

    def test_youtube_does_not_change_commercial_discovery(self):
        from auctions.services import get_public_hashtag_posts

        original_ids = set(
            get_public_hashtag_posts(self.tag)
            .values_list("pk", flat=True)
        )

        self.assertNotIn(self.video.pk, original_ids)
        self.assertNotIn(self.playlist.pk, original_ids)

    def test_youtube_hashtag_visibility_boundaries(self):
        from auctions.youtube_discovery import (
            get_hashtag_browsing_posts,
        )

        private = self.make_post(
            "PrivateVideo", VIDEO, is_public=False
        )

        paid = self.make_post(
            "PaidVideo", VIDEO, is_paid=True
        )

        deleted = self.make_post(
            "DeletedVideo",
            VIDEO,
            deleted_at=timezone.now(),
        )

        fake = self.make_post(
            "FakeYouTube",
            "https://youtube.com.example.org/watch?v=L2x5Z4zvroE",
        )

        ids = list(
            get_hashtag_browsing_posts(self.tag)
            .values_list("pk", flat=True)
        )

        self.assertIn(self.video.pk, ids)
        self.assertIn(self.playlist.pk, ids)

        for post in (private, paid, deleted, fake):
            self.assertNotIn(post.pk, ids)

        self.assertEqual(len(ids), len(set(ids)))
