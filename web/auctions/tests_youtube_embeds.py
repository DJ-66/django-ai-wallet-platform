from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import patch

from django.test import SimpleTestCase
from django.template.loader import render_to_string

from auctions.youtube_embeds import parse_youtube_url
from auctions.templatetags.youtube_media import (
    extract_youtube_media,
    post_youtube_media,
)
from auctions.founder_youtube_showcase import (
    select_founder_youtube_post,
)

VIDEO = "L2x5Z4zvroE"
WATCH = f"https://www.youtube.com/watch?v={VIDEO}"
PLAYLIST = "https://www.youtube.com/playlist?list=PL1234567890abcdefghijk"


def make_post(**overrides):
    user = NS(
        pk=7,
        username="KYRA",
        profile=NS(is_platform_account=False),
    )

    data = dict(
        pk=101,
        id=101,
        user=user,
        user_id=7,
        content=WATCH,
        display_content=WATCH,
        is_public=True,
        is_paid=False,
        is_pinned=True,
        deleted_at=None,
        created_at=datetime.now(timezone.utc),
    )

    data.update(overrides)

    return NS(**data)


class YouTubeTests(SimpleTestCase):

    def test_supported_video_urls(self):
        for url in (
            WATCH,
            WATCH + "&si=tracking",
            f"https://youtu.be/{VIDEO}",
            f"https://www.youtube.com/shorts/{VIDEO}",
            f"https://m.youtube.com/watch?v={VIDEO}",
        ):
            with self.subTest(url=url):
                result = parse_youtube_url(url)
                self.assertEqual(result["id"], VIDEO)
                self.assertEqual(result["kind"], "video")

    def test_playlist(self):
        self.assertEqual(
            parse_youtube_url(PLAYLIST)["kind"],
            "playlist",
        )

    def test_combined_video_playlist_context(self):
        video = "BwrEwgg0cDU"
        playlist = "PL5r8dTpHu6CyW0at2Bkp2IUILpN9i_deJ"

        result = parse_youtube_url(
            "https://www.youtube.com/watch?v="
            + video + "&list=" + playlist
        )

        self.assertEqual(result["kind"], "playlist")
        self.assertEqual(result["id"], playlist)

        self.assertIn(
            "/embed/" + video,
            result["embed_url"],
        )

        self.assertIn(
            "list=" + playlist,
            result["embed_url"],
        )

    def test_invalid_playlist_preserves_valid_video(self):
        result = parse_youtube_url(
            WATCH + "&list=invalid"
        )

        self.assertEqual(result["kind"], "video")
        self.assertEqual(result["id"], VIDEO)

    def test_combined_playlist_rendering(self):
        url = (
            "https://www.youtube.com/watch?v=BwrEwgg0cDU"
            "&list=PL5r8dTpHu6CyW0at2Bkp2IUILpN9i_deJ"
        )

        result = post_youtube_media(
            {"language": "en"},
            make_post(
                content=url,
                display_content=url,
            ),
        )

        self.assertEqual(len(result["youtube_media"]), 1)

        media = result["youtube_media"][0]

        self.assertEqual(media["kind"], "playlist")
        self.assertIn(
            "/embed/BwrEwgg0cDU",
            media["embed_url"],
        )

    def test_invalid_urls(self):
        for url in (
            "http://youtu.be/" + VIDEO,
            "https://youtube.com.evil.example/watch?v=" + VIDEO,
            "https://youtube.com@evil.example/watch?v=" + VIDEO,
            "https://evil.example@youtube.com/watch?v=" + VIDEO,
            "https://youtube.com:8443/watch?v=" + VIDEO,
            WATCH + "&v=AAAAAAAAAAA",
            "https://youtu.be/" + VIDEO + "/extra",
            "javascript:alert(1)",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNone(parse_youtube_url(url))

    def test_deduplication(self):
        result = extract_youtube_media(
            WATCH + "\n\nhttps://youtu.be/" + VIDEO
        )
        self.assertEqual(len(result), 1)

    def test_raw_iframe_rejected(self):
        self.assertEqual(
            extract_youtube_media(
                '<iframe src="' + WATCH + '"></iframe>'
            ),
            [],
        )

    def test_code_block_ignored(self):
        self.assertEqual(
            extract_youtube_media(
                "```\n" + WATCH + "\n```"
            ),
            [],
        )

    def test_three_player_limit(self):
        content = "\n\n".join(
            "https://youtu.be/" + str(i) * 11
            for i in range(1, 6)
        )
        self.assertEqual(
            len(extract_youtube_media(content)), 3
        )

    def test_public_post(self):
        result = post_youtube_media(
            {"language": "en"}, make_post()
        )

        html = render_to_string(
            "auctions/includes/_post_youtube.html",
            result,
        )

        self.assertIn("fanz-youtube-load", html)
        self.assertNotIn("<iframe", html)

    def test_private_paid_deleted_excluded(self):
        for overrides in (
            {"is_public": False},
            {"is_paid": True},
            {"deleted_at": datetime.now(timezone.utc)},
        ):
            result = post_youtube_media(
                {"language": "en"},
                make_post(**overrides),
            )

            self.assertEqual(result["youtube_media"], [])

    def test_translation_cannot_inject_player(self):
        result = post_youtube_media(
            {"language": "es"},
            make_post(
                display_content="https://youtu.be/AAAAAAAAAAA"
            ),
        )

        self.assertEqual(result["youtube_media"], [])

    def test_localized_controls(self):
        for lang, label in (
            ("en", "Load YouTube video"),
            ("es", "Cargar video de YouTube"),
            ("pt", "Carregar vídeo do YouTube"),
        ):
            result = post_youtube_media(
                {"language": lang}, make_post()
            )

            self.assertEqual(
                result["youtube_media"][0]["label"],
                label,
            )

    def test_community_classification(self):
        for content, excluded in (
            (WATCH, True),
            (PLAYLIST, True),
            ("[Video](" + WATCH + ")", True),
            ("Ordinary post #Music", False),
            ("I like YouTube", False),
            ("https://example.com", False),
            ("```\n" + WATCH + "\n```", False),
        ):
            self.assertEqual(
                bool(extract_youtube_media(content)),
                excluded,
            )



class FounderMultimediaEligibilityTests(SimpleTestCase):

    def media_for(self, username, content=WATCH, viewer=None):
        author = NS(
            pk=7,
            username=username,
            profile=NS(is_platform_account=True),
        )

        post = make_post(
            user=author,
            content=content,
            display_content=content,
        )

        return post_youtube_media(
            {
                "language": "en",
                "request": NS(user=viewer),
            },
            post,
        )["youtube_media"]

    def test_all_four_founder_lengths_allow_video(self):
        for name in ("D", "DJ", "ABC", "KYRA"):
            with self.subTest(name=name):
                media = self.media_for(name)

                self.assertEqual(len(media), 1)
                self.assertEqual(media[0]["kind"], "video")

    def test_all_four_founder_lengths_allow_playlist(self):
        for name in ("D", "DJ", "ABC", "FANZ"):
            with self.subTest(name=name):
                media = self.media_for(name, PLAYLIST)

                self.assertEqual(len(media), 1)
                self.assertEqual(media[0]["kind"], "playlist")

    def test_nonfounder_names_deny_video(self):
        for name in ("Fashion", "Music", "creator"):
            with self.subTest(name=name):
                self.assertEqual(self.media_for(name), [])

    def test_nonfounder_names_deny_playlist(self):
        for name in ("Fashion", "Music", "creator"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.media_for(name, PLAYLIST), []
                )

    def test_founder_viewer_cannot_grant_privilege(self):
        viewer = NS(
            pk=1,
            username="DJ",
            is_authenticated=True,
            is_superuser=True,
        )

        self.assertEqual(
            self.media_for("Fashion", WATCH, viewer), []
        )

        self.assertEqual(
            self.media_for("Fashion", PLAYLIST, viewer), []
        )

    def test_nonfounder_viewer_can_watch_founder_media(self):
        viewer = NS(
            pk=99,
            username="ordinary_viewer",
            is_authenticated=True,
        )

        self.assertEqual(
            len(self.media_for("DJ", WATCH, viewer)), 1
        )

    def test_canonical_numeric_and_symbol_handles(self):
        for name in ("1234", "A+B", "A_B", "A-B", "A.B"):
            with self.subTest(name=name):
                self.assertEqual(
                    len(self.media_for(name)), 1
                )

    def test_invalid_founder_characters_denied(self):
        for name in ("", "A!B", "A/B", "A B", "ABCDE"):
            with self.subTest(name=name):
                self.assertEqual(self.media_for(name), [])

    def test_missing_author_denied(self):
        post = make_post(user=None)

        self.assertEqual(
            post_youtube_media({}, post)["youtube_media"],
            [],
        )

    def test_nonfounder_caption_preserves_hyperlink(self):
        from auctions.templatetags.youtube_media import (
            youtube_post_caption,
        )

        author = NS(
            pk=7,
            username="Fashion",
            profile=NS(is_platform_account=True),
        )

        for url in (WATCH, PLAYLIST):
            with self.subTest(url=url):
                post = make_post(
                    user=author,
                    content=url,
                    display_content=url,
                )

                html = str(youtube_post_caption(post))

                self.assertIn(url, html)
                self.assertIn("<a ", html)
                self.assertNotIn("<iframe", html)
                self.assertEqual(post.content, url)

    def test_nonfounder_player_markup_absent(self):
        media = self.media_for("Fashion", PLAYLIST)

        html = render_to_string(
            "auctions/includes/_post_youtube.html",
            {"youtube_media": media},
        )

        self.assertNotIn("fanz-youtube-load", html)
        self.assertNotIn("data-youtube-src", html)
        self.assertNotIn("<iframe", html)



class FounderYouTubeTests(SimpleTestCase):

    @patch(
        "auctions.founder_youtube_showcase."
        "FounderAccount.objects.filter"
    )
    def test_eligible_founder(self, lookup):
        lookup.return_value.exists.return_value = True

        post = make_post()

        self.assertIs(
            select_founder_youtube_post(
                profile_user=post.user,
                posts=[post],
                language="en",
            ),
            post,
        )

        self.assertEqual(
            lookup.call_args.kwargs["current_account"],
            post.user,
        )

    @patch(
        "auctions.founder_youtube_showcase."
        "FounderAccount.objects.filter"
    )
    def test_short_username_not_enough(self, lookup):
        lookup.return_value.exists.return_value = False

        post = make_post()

        self.assertIsNone(
            select_founder_youtube_post(
                profile_user=post.user,
                posts=[post],
                language="en",
            )
        )

    @patch(
        "auctions.founder_youtube_showcase."
        "FounderAccount.objects.filter"
    )
    def test_ineligible_posts(self, lookup):
        lookup.return_value.exists.return_value = True

        for overrides in (
            {"is_paid": True},
            {"is_public": False},
            {"is_pinned": False},
            {"user_id": 999},
            {"deleted_at": datetime.now(timezone.utc)},
            {
                "content": "No video",
                "display_content": "No video",
            },
        ):
            post = make_post(**overrides)

            self.assertIsNone(
                select_founder_youtube_post(
                    profile_user=post.user,
                    posts=[post],
                    language="en",
                )
            )
