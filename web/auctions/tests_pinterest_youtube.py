"""Pinterest sharing for authorized public YouTube posts."""

from datetime import datetime, timezone
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase
from django.template.loader import render_to_string
from django.urls import reverse

from auctions.templatetags.pinterest_share import (
    pinterest_share_url,
)


VIDEO = "8ccwKgel_W4"

WATCH = (
    "https://www.youtube.com/watch?v=" + VIDEO
)

THUMBNAIL = (
    "https://i.ytimg.com/vi/"
    + VIDEO
    + "/hqdefault.jpg"
)

PLAYLIST = (
    "https://www.youtube.com/playlist"
    "?list=PL1234567890abcdefghijk"
)


def make_post(**overrides):

    data = dict(
        pk=123,
        id=123,
        title="Dark House Radio",
        display_title="Dark House Radio",
        content=WATCH,
        display_content=WATCH,
        user=NS(
            pk=7,
            username="Dark",
        ),
        is_public=True,
        is_paid=False,
        deleted_at=None,
        image=None,
        media=NS(all=lambda: []),
    )

    data.update(overrides)

    return NS(**data)


class YouTubePinterestTests(SimpleTestCase):

    def share(self, post=None, **context):

        return pinterest_share_url(
            {
                "request": object(),
                "language": "en",
                **context,
            },
            post or make_post(),
        )

    def query(self, url):

        parsed = urlsplit(url)

        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(
            parsed.netloc,
            "www.pinterest.com",
        )

        return parse_qs(parsed.query)

    def test_public_founder_video(self):

        query = self.query(self.share())

        self.assertEqual(
            query["media"],
            [THUMBNAIL],
        )

        self.assertEqual(
            query["url"],
            [
                "https://fanz.to"
                + reverse("post_detail", args=[123])
            ],
        )

        self.assertIn(
            "Fanz.to/Dark",
            query["description"][0],
        )

    def test_supported_video_url_variants(self):

        for url in (
            WATCH,
            f"https://youtu.be/{VIDEO}",
            f"https://www.youtube.com/shorts/{VIDEO}",
            f"https://m.youtube.com/watch?v={VIDEO}",
        ):

            with self.subTest(url=url):

                post = make_post(
                    content=url,
                    display_content=url,
                )

                self.assertEqual(
                    self.query(self.share(post))["media"],
                    [THUMBNAIL],
                )

    def test_private_post_denied(self):

        self.assertEqual(
            self.share(make_post(is_public=False)),
            "",
        )

    def test_deleted_post_denied(self):

        self.assertEqual(
            self.share(
                make_post(
                    deleted_at=datetime.now(timezone.utc),
                )
            ),
            "",
        )

    def test_unsaved_post_denied(self):

        self.assertEqual(
            self.share(make_post(pk=None)),
            "",
        )

    def test_nonfounder_denied(self):

        self.assertEqual(
            self.share(
                make_post(
                    user=NS(
                        pk=7,
                        username="ordinary_creator",
                    )
                )
            ),
            "",
        )

    def test_missing_author_denied(self):

        self.assertEqual(
            self.share(make_post(user=None)),
            "",
        )

    def test_missing_request_denied(self):

        self.assertEqual(
            pinterest_share_url({}, make_post()),
            "",
        )

    def test_deceptive_youtube_host_denied(self):

        url = (
            "https://youtube.com.example.org/watch?v="
            + VIDEO
        )

        self.assertEqual(
            self.share(
                make_post(
                    content=url,
                    display_content=url,
                )
            ),
            "",
        )

    def test_invalid_video_identifier_denied(self):

        url = "https://youtu.be/invalid"

        self.assertEqual(
            self.share(
                make_post(
                    content=url,
                    display_content=url,
                )
            ),
            "",
        )

    def test_translation_cannot_inject_video(self):

        self.assertEqual(
            self.share(
                make_post(
                    content="Ordinary caption",
                    display_content=WATCH,
                )
            ),
            "",
        )

    def test_translation_cannot_replace_video(self):

        self.assertEqual(
            self.share(
                make_post(
                    display_content=(
                        "https://youtu.be/AAAAAAAAAAA"
                    ),
                )
            ),
            "",
        )

    def test_playlist_only_deferred(self):

        self.assertEqual(
            self.share(
                make_post(
                    content=PLAYLIST,
                    display_content=PLAYLIST,
                )
            ),
            "",
        )

    def test_no_promotion_required(self):

        post = make_post(
            alltags_promotion=None,
        )

        self.assertTrue(self.share(post))

    def test_existing_local_image_takes_precedence(self):

        post = make_post(
            image=NS(
                url="/media/feed/example.webp",
            )
        )

        self.assertEqual(
            self.query(self.share(post))["media"],
            [
                "https://fanz.to/media/feed/example.webp",
            ],
        )

    def test_existing_external_image_rejected(self):

        post = make_post(
            image=NS(
                url="https://example.org/artwork.jpg",
            )
        )

        self.assertEqual(self.share(post), "")

    def test_localized_sharing(self):

        for lang in ("en", "es", "pt"):

            with self.subTest(language=lang):

                query = self.query(
                    self.share(language=lang)
                )

                self.assertEqual(
                    query["media"],
                    [THUMBNAIL],
                )

    def test_pinterest_button_rendered(self):

        html = render_to_string(
            "auctions/includes/_pinterest_share.html",
            {
                "post": make_post(),
                "request": object(),
                "language": "en",
            },
        )

        self.assertIn(
            'pinterest-share-btn',
            html,
        )

        self.assertIn(
            'www.pinterest.com/pin/create/button/',
            html,
        )


from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from auctions.models import (
    FeedPost,
    Hashtag,
    AllTagsPromotion,
)


class PinterestPremiumBoundaryTests(SimpleTestCase):

    @patch(
        "auctions.premium_covers.premium_cover_presentation",
        return_value=None,
    )
    def test_premium_without_cover_never_uses_youtube(
        self, presentation,
    ):
        post = make_post(is_paid=True)

        self.assertEqual(
            pinterest_share_url(
                {"request": object()},
                post,
            ),
            "",
        )


class YouTubePinterestHTTPTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.creator = User.objects.create_user(
            username="Dark",
        )

        self.viewer = User.objects.create_user(
            username="pinterest_viewer",
        )

        self.post = FeedPost.objects.create(
            user=self.creator,
            title="Dark House Pinterest Probe",
            content=WATCH,
            is_public=True,
            is_paid=False,
        )

        self.tag = Hashtag.objects.create(
            name="pinterestprobe",
        )

        self.post.hashtags.add(self.tag)

    def assert_pinterest(self, response):
        self.assertEqual(response.status_code, 200)

        self.assertContains(
            response,
            "pinterest-share-btn",
        )

        self.assertContains(
            response,
            "www.pinterest.com/pin/create/button/",
        )

        self.assertContains(
            response,
            "i.ytimg.com",
        )

    def test_public_profile(self):
        self.assert_pinterest(
            self.client.get(
                reverse(
                    "public_profile_root",
                    args=[self.creator.username],
                ),
                {"lang": "en"},
                follow=True,
            )
        )

    def test_direct_post(self):
        self.assert_pinterest(
            self.client.get(
                reverse(
                    "post_detail",
                    args=[self.post.pk],
                ),
                {"lang": "en"},
                follow=True,
            )
        )

    def test_hashtag_feed_without_promotion(self):
        self.assertFalse(
            AllTagsPromotion.objects.filter(
                post=self.post,
            ).exists()
        )

        self.assert_pinterest(
            self.client.get(
                reverse(
                    "hashtag_feed",
                    args=[self.tag.name],
                ),
                {"lang": "en"},
                follow=True,
            )
        )

        self.assertFalse(
            AllTagsPromotion.objects.filter(
                post=self.post,
            ).exists()
        )

    def test_owner_and_visitor_sharing(self):
        for user in (self.creator, self.viewer):

            with self.subTest(user=user.username):

                self.client.force_login(user)

                self.assert_pinterest(
                    self.client.get(
                        reverse(
                            "public_profile_root",
                            args=[self.creator.username],
                        ),
                        {"lang": "en"},
                        follow=True,
                    )
                )

    def test_private_video_not_shared(self):
        FeedPost.objects.filter(
            pk=self.post.pk,
        ).update(is_public=False)

        response = self.client.get(
            reverse(
                "public_profile_root",
                args=[self.creator.username],
            ),
            {"lang": "en"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.assertNotContains(
            response,
            "Dark House Pinterest Probe",
        )

        self.assertNotContains(
            response,
            "i.ytimg.com",
        )


class YouTubePinterestPlaylistContextTests(SimpleTestCase):

    def share(self, post):
        return pinterest_share_url(
            {
                "request": object(),
                "language": "en",
            },
            post,
        )

    def test_video_with_playlist_context(self):

        fixtures = (
            (
                "oPUnEDUfFm0",
                "PL5r8dTpHu6CwGNus6UBiDWec2OtKNmhgp",
            ),
            (
                "BwrEwgg0cDU",
                "PL5r8dTpHu6CyW0at2Bkp2IUILpN9i_deJ",
            ),
        )

        for video_id, playlist_id in fixtures:

            with self.subTest(video=video_id):

                url = (
                    "https://www.youtube.com/watch?v="
                    + video_id
                    + "&list="
                    + playlist_id
                )

                post = make_post(
                    content=url,
                    display_content=url,
                    user=NS(pk=7, username="KYRA"),
                )

                query = parse_qs(
                    urlsplit(self.share(post)).query
                )

                self.assertEqual(
                    query["media"],
                    [
                        "https://i.ytimg.com/vi/"
                        + video_id
                        + "/hqdefault.jpg"
                    ],
                )

                self.assertEqual(
                    query["url"],
                    [
                        "https://fanz.to"
                        + reverse(
                            "post_detail",
                            args=[post.pk],
                        )
                    ],
                )

    def test_short_video_with_playlist_context(self):

        url = (
            "https://youtu.be/oPUnEDUfFm0"
            "?list=PL5r8dTpHu6CwGNus6UBiDWec2OtKNmhgp"
        )

        post = make_post(
            content=url,
            display_content=url,
        )

        query = parse_qs(
            urlsplit(self.share(post)).query
        )

        self.assertEqual(
            query["media"],
            [
                "https://i.ytimg.com/vi/"
                "oPUnEDUfFm0/hqdefault.jpg"
            ],
        )

    def test_playlist_without_video_remains_unsupported(self):

        post = make_post(
            content=PLAYLIST,
            display_content=PLAYLIST,
        )

        self.assertEqual(self.share(post), "")

    def test_private_playlist_context_denied(self):

        url = (
            "https://www.youtube.com/watch?v=oPUnEDUfFm0"
            "&list=PL5r8dTpHu6CwGNus6UBiDWec2OtKNmhgp"
        )

        post = make_post(
            content=url,
            display_content=url,
            is_public=False,
        )

        self.assertEqual(self.share(post), "")

    def test_nonfounder_playlist_context_denied(self):

        url = (
            "https://www.youtube.com/watch?v=oPUnEDUfFm0"
            "&list=PL5r8dTpHu6CwGNus6UBiDWec2OtKNmhgp"
        )

        post = make_post(
            content=url,
            display_content=url,
            user=NS(pk=7, username="ordinary_creator"),
        )

        self.assertEqual(self.share(post), "")
