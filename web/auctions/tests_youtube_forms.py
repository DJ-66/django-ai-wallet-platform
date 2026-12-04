from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.utils.translation import override

from auctions.forms import FeedPostForm


VIDEO = "https://www.youtube.com/watch?v=L2x5Z4zvroE"

PLAYLIST = (
    "https://www.youtube.com/playlist"
    "?list=PL1234567890abcdefghijk"
)


class YouTubeFormTests(SimpleTestCase):

    def make_form(self, content, paid=False, upload=None):
        data = {
            "title": "YouTube validation",
            "content": content,
            "media_type": "video" if upload else "image",
            "is_public": not paid,
            "is_paid": paid,
            "unlock_price": 250 if paid else 0,
        }

        files = {"images": [upload]} if upload else {}

        return FeedPostForm(
            data=data,
            files=files,
            current_username="testcreator",
        )

    def test_free_youtube_video(self):
        form = self.make_form(VIDEO)
        self.assertTrue(form.is_valid(), form.errors)

    def test_free_youtube_playlist(self):
        form = self.make_form(PLAYLIST)
        self.assertTrue(form.is_valid(), form.errors)

    def test_paid_youtube_video_rejected(self):
        expected = {
            "en": "YouTube videos and playlists are free to watch",
            "es": "Los videos y las listas de reproducción de YouTube son gratuitos",
            "pt": "Os vídeos e playlists do YouTube são gratuitos",
        }

        for language, message in expected.items():
            with self.subTest(language=language), override(language):
                form = self.make_form(VIDEO, paid=True)

                self.assertFalse(form.is_valid())
                self.assertIn("is_paid", form.errors)
                self.assertIn(
                    message,
                    str(form.errors["is_paid"]),
                )

    def test_paid_youtube_playlist_rejected(self):
        form = self.make_form(PLAYLIST, paid=True)

        self.assertFalse(form.is_valid())
        self.assertIn("is_paid", form.errors)

    def test_uploaded_premium_video_preserved(self):
        upload = SimpleUploadedFile(
            "fixture.mp4",
            b"synthetic-test-media",
            content_type="video/mp4",
        )

        form = self.make_form(
            "Uploaded premium video",
            paid=True,
            upload=upload,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_premium_upload_with_youtube_reference(self):
        upload = SimpleUploadedFile(
            "fixture.mp4",
            b"synthetic-test-media",
            content_type="video/mp4",
        )

        form = self.make_form(
            "Premium uploaded content. Reference: " + VIDEO,
            paid=True,
            upload=upload,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_ordinary_free_post_preserved(self):
        form = self.make_form("Ordinary FANZ community post")

        self.assertTrue(form.is_valid(), form.errors)
