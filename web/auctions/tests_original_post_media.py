"""Regression tests for original YouTube media synchronization."""

import unittest

from auctions.original_post_media import (
    MediaSynchronizationError,
    media_lines,
    standalone_media_url,
    synchronize_media_line,
)


OLD = "https://www.youtube.com/watch?v=BwrEwgg0cDU"
NEW = "https://www.youtube.com/watch?v=FdI41LI5xKA"

PLAYLIST = (
    "https://www.youtube.com/playlist?"
    "list=PL5r8dTpHu6CyW0at2Bkp2IUILpN9i_deJ"
)

COMBINED = (
    OLD + "&list=PL5r8dTpHu6CyW0at2Bkp2IUILpN9i_deJ"
)


class OriginalPostMediaTests(unittest.TestCase):

    def replace(self, content, old=OLD, new=NEW):
        return synchronize_media_line(
            content,
            old_media=standalone_media_url(old),
            new_media=standalone_media_url(new),
        )

    def test_video_recognition(self):
        self.assertEqual(
            standalone_media_url(OLD)["kind"],
            "video",
        )

    def test_bare_domain_recognition(self):
        self.assertEqual(
            standalone_media_url(
                OLD.removeprefix("https://")
            )["kind"],
            "video",
        )

    def test_playlist_recognition(self):
        self.assertEqual(
            standalone_media_url(PLAYLIST)["kind"],
            "playlist",
        )

    def test_combined_playlist_recognition(self):
        self.assertEqual(
            standalone_media_url(COMBINED)["kind"],
            "playlist",
        )

    def test_video_replacement(self):
        self.assertEqual(self.replace(OLD), NEW)

    def test_video_to_playlist(self):
        self.assertEqual(
            self.replace(OLD, OLD, PLAYLIST),
            PLAYLIST,
        )

    def test_playlist_to_video(self):
        self.assertEqual(
            self.replace(PLAYLIST, PLAYLIST, NEW),
            NEW,
        )

    def test_combined_to_standalone(self):
        self.assertEqual(
            self.replace(COMBINED, COMBINED, PLAYLIST),
            PLAYLIST,
        )

    def test_localized_prose_preserved(self):
        for caption in (
            "Enjoy the latest KYRA mix.",
            "Disfruta de la mezcla de KYRA.",
            "Aproveite a mixagem de KYRA.",
        ):
            with self.subTest(caption=caption):
                self.assertEqual(
                    self.replace(
                        f"{caption}\n\n{OLD}\n\n#dark #kyra"
                    ),
                    f"{caption}\n\n{NEW}\n\n#dark #kyra",
                )

    def test_already_synchronized(self):
        self.assertEqual(self.replace(NEW), NEW)

    def test_whitespace_preserved(self):
        self.assertEqual(
            self.replace(f"  {OLD}\n"),
            f"  {NEW}\n",
        )

    def test_crlf_preserved(self):
        self.assertEqual(
            self.replace(f"Caption\r\n{OLD}\r\n"),
            f"Caption\r\n{NEW}\r\n",
        )

    def test_bare_url_replacement(self):
        self.assertEqual(
            self.replace(OLD.removeprefix("https://")),
            NEW,
        )

    def test_missing_url_rejected(self):
        with self.assertRaises(MediaSynchronizationError):
            self.replace("Caption only")

    def test_multiple_urls_rejected(self):
        with self.assertRaises(MediaSynchronizationError):
            self.replace(f"{OLD}\n{NEW}")

    def test_conflicting_url_rejected(self):
        with self.assertRaises(MediaSynchronizationError):
            self.replace(
                "https://www.youtube.com/watch?v=M7lc1UVf-VE"
            )

    def test_markdown_requires_review(self):
        with self.assertRaises(MediaSynchronizationError):
            self.replace(f"[Watch video]({OLD})")

    def test_non_youtube_excluded(self):
        self.assertIsNone(
            standalone_media_url("https://example.com")
        )

    def test_empty_content_excluded(self):
        self.assertIsNone(standalone_media_url(""))

    def test_http_excluded(self):
        self.assertIsNone(
            standalone_media_url(
                OLD.replace("https:", "http:")
            )
        )

    def test_starting_video_distinction(self):
        self.assertNotEqual(
            standalone_media_url(COMBINED)["embed_url"],
            standalone_media_url(PLAYLIST)["embed_url"],
        )

    def test_media_line_detection(self):
        self.assertEqual(
            len(media_lines(f"Caption\n{OLD}\n#kyra")),
            1,
        )

    def test_backtick_code_block_ignored(self):
        self.assertEqual(
            media_lines(f"```\\n{OLD}\\n```".replace("\\n", "\n")),
            [],
        )

    def test_tilde_code_block_ignored(self):
        self.assertEqual(
            media_lines(f"~~~\\n{OLD}\\n~~~".replace("\\n", "\n")),
            [],
        )

    def test_unclosed_code_block_ignored(self):
        self.assertEqual(
            media_lines(f"```\\n{OLD}".replace("\\n", "\n")),
            [],
        )

    def test_real_url_after_code_block(self):
        content = f"```\\n{OLD}\\n```\\n{NEW}".replace("\\n", "\n")
        matches = media_lines(content)
        self.assertEqual(len(matches), 1)
        self.assertEqual(
            matches[0][1]["url"],
            NEW,
        )
