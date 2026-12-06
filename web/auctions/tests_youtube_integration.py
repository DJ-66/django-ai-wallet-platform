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

    def test_public_youtube_posts_share_discovery_policy(self):
        from auctions.services import (
            get_public_hashtag_posts,
            get_public_hashtag_post_count,
        )
        from auctions.youtube_discovery import (
            get_hashtag_browsing_posts,
        )

        commercial_ids = list(
            get_public_hashtag_posts(self.tag)
            .values_list("pk", flat=True)
        )

        browsing_ids = list(
            get_hashtag_browsing_posts(self.tag)
            .values_list("pk", flat=True)
        )

        self.assertIn(self.video.pk, commercial_ids)
        self.assertIn(self.playlist.pk, commercial_ids)

        self.assertEqual(commercial_ids, browsing_ids)

        self.assertEqual(
            len(commercial_ids),
            len(set(commercial_ids)),
        )

        self.assertEqual(
            get_public_hashtag_post_count(self.tag),
            len(commercial_ids),
        )

    def test_youtube_hashtag_visibility_boundaries(self):
        from auctions.youtube_discovery import (
            get_hashtag_browsing_posts,
        )
        from auctions.templatetags.youtube_media import (
            extract_youtube_media,
        )

        private = self.make_post(
            "PrivateVideo", VIDEO, is_public=False
        )

        paid = self.make_post(
            "PaidVideo", VIDEO, is_paid=True, is_public=True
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

        # Public visibility and premium access are independent.
        # This is a listing assertion, not upload authorization.
        paid.refresh_from_db()
        self.assertTrue(paid.is_public)
        self.assertTrue(paid.is_paid)
        self.assertIn(paid.pk, ids)

        self.assertNotIn(private.pk, ids)
        self.assertNotIn(deleted.pk, ids)

        # An ordinary public text/link post remains discoverable.
        self.assertIn(fake.pk, ids)

        # A deceptive hostname must never become a YouTube player.
        self.assertFalse(
            extract_youtube_media(fake.content)
        )

        self.assertEqual(len(ids), len(set(ids)))

class FounderMultimediaHTTPTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.founder = User.objects.create_user(
            username="DJ"
        )

        self.fashion = User.objects.create_user(
            username="Fashion"
        )

        self.short_name = User.objects.create_user(
            username="KYRA"
        )

        self.viewer = User.objects.create_user(
            username="ordinary_viewer"
        )

        self.tag = Hashtag.objects.create(
            name="foundermultimediaprobe"
        )

        self.fashion_video = self.make_post(
            self.fashion, "FashionVideoProbe", VIDEO
        )

        self.fashion_playlist = self.make_post(
            self.fashion, "FashionPlaylistProbe", PLAYLIST
        )

        self.founder_video = self.make_post(
            self.founder, "FounderVideoProbe", VIDEO
        )

        self.short_playlist = self.make_post(
            self.short_name, "ShortNamePlaylistProbe", PLAYLIST
        )

    def make_post(self, author, title, content):
        post = FeedPost.objects.create(
            user=author,
            title=title,
            content=content,
            is_public=True,
            is_paid=False,
        )

        post.hashtags.add(self.tag)

        return post

    def profile(self, user):
        return self.client.get(
            reverse(
                "public_profile_root",
                args=[user.username],
            ),
            {"lang": "en"},
        )

    def detail(self, post):
        return self.client.get(
            reverse("post_detail", args=[post.pk]),
            {"lang": "en"},
        )

    def assert_player_denied(self, response, post):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, post.title)
        self.assertContains(response, post.content)

        self.assertNotContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed',
        )

    def test_fashion_profile_has_links_without_players(self):
        response = self.profile(self.fashion)

        for post in (
            self.fashion_video,
            self.fashion_playlist,
        ):
            self.assert_player_denied(response, post)

    def test_fashion_video_detail_has_no_player(self):
        self.assert_player_denied(
            self.detail(self.fashion_video),
            self.fashion_video,
        )

    def test_fashion_playlist_detail_has_no_player(self):
        self.assert_player_denied(
            self.detail(self.fashion_playlist),
            self.fashion_playlist,
        )

    def test_founder_viewer_cannot_enable_fashion_player(self):
        self.client.force_login(self.founder)

        self.assert_player_denied(
            self.profile(self.fashion),
            self.fashion_playlist,
        )

    def test_fashion_owner_cannot_enable_player(self):
        self.client.force_login(self.fashion)

        self.assert_player_denied(
            self.detail(self.fashion_video),
            self.fashion_video,
        )

    def test_founder_video_player_preserved(self):
        self.client.force_login(self.viewer)

        response = self.detail(self.founder_video)

        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed/L2x5Z4zvroE?',
        )

    def test_four_character_name_without_property_can_embed(self):
        self.assertFalse(
            FounderAccount.objects.filter(
                current_account=self.short_name
            ).exists()
        )

        response = self.profile(self.short_name)

        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed?',
        )

        self.assertContains(
            response,
            "PL1234567890abcdefghijk",
        )

    def test_hashtag_browsing_enforces_author_eligibility(self):
        response = self.client.get(
            reverse(
                "hashtag_feed",
                args=[self.tag.name],
            ),
            {"lang": "en"},
        )

        self.assertEqual(response.status_code, 200)

        self.assertContains(
            response,
            "FashionVideoProbe",
        )

        self.assertContains(
            response,
            "FounderVideoProbe",
        )

        # Only the two eligible authors may emit players.
        self.assertContains(
            response,
            'data-youtube-src="https://www.youtube-nocookie.com/embed',
            count=2,
        )

    def test_pinned_fashion_post_cannot_embed(self):
        self.fashion_playlist.is_pinned = True

        self.fashion_playlist.save(
            update_fields=["is_pinned"]
        )

        self.assert_player_denied(
            self.profile(self.fashion),
            self.fashion_playlist,
        )

    def test_platform_account_flag_does_not_grant_player(self):
        from auctions.models import UserProfile

        profile, _ = UserProfile.objects.get_or_create(
            user=self.fashion
        )

        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])

        self.assert_player_denied(
            self.profile(self.fashion),
            self.fashion_video,
        )
