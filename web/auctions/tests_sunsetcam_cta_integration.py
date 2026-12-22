"""Database integration tests for SunsetCam marketing CTAs."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from PIL import Image

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from auctions.management.commands.process_sunsetcam_capture import (
    CAPTURE_COPY,
    Command,
)
from auctions.models import (
    FeedPost,
    FeedPostMedia,
    FeedPostTranslation,
    SunsetCamCapture,
    UserProfile,
)
from auctions.sunsetcam_cta import (
    decorate_sunsetcam_caption,
)


class SunsetCamCTAIntegrationTests(TestCase):

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name)

        media = override_settings(
            MEDIA_ROOT=str(root / "media"),
        )
        media.enable()
        self.addCleanup(media.disable)

        self.source = root / "capture.jpg"

        Image.new(
            "RGB",
            (1280, 720),
            color=(230, 140, 60),
        ).save(self.source, format="JPEG")

        self.user = get_user_model().objects.create_user(
            username="SunsetCam",
        )

        self.profile, _ = UserProfile.objects.get_or_create(
            user=self.user,
        )

        self.profile.is_platform_account = True
        self.profile.save(
            update_fields=["is_platform_account"],
        )

        self.now = datetime(
            2026, 11, 24, 12, 0,
            tzinfo=ZoneInfo("America/Asuncion"),
        )

        self.capture_type = SunsetCamCapture.CAPTURE_MIDDAY
        self.command = Command()

    def publish(self, when=None):
        return self.command._create_post(
            now_local=when or self.now,
            capture_type=self.capture_type,
            source_path=self.source,
        )

    def test_authorized_publication(self):
        post, created = self.publish()

        self.assertTrue(created)
        self.assertEqual(post.user_id, self.user.pk)
        self.assertTrue(post.is_public)
        self.assertFalse(post.is_paid)
        self.assertEqual(post.unlock_price, 0)

        capture = SunsetCamCapture.objects.get(post=post)

        expected = decorate_sunsetcam_caption(
            content=CAPTURE_COPY[self.capture_type]["en"][1],
            language="en",
            capture_number=capture.pk,
        )

        post.refresh_from_db()
        self.assertEqual(post.content, expected)

        self.assertEqual(
            FeedPostMedia.objects.filter(
                post=post,
                is_active=True,
            ).count(),
            1,
        )

    def test_all_translations_aligned(self):
        post, created = self.publish()
        self.assertTrue(created)

        capture = SunsetCamCapture.objects.get(post=post)

        translations = {
            row.language: row
            for row in FeedPostTranslation.objects.filter(
                post=post,
            )
        }

        self.assertEqual(
            set(translations),
            {"en", "es", "pt"},
        )

        for language, (title, content) in (
            CAPTURE_COPY[self.capture_type].items()
        ):
            with self.subTest(language=language):
                expected = decorate_sunsetcam_caption(
                    content=content,
                    language=language,
                    capture_number=capture.pk,
                )

                self.assertEqual(
                    translations[language].content,
                    expected,
                )

                self.assertEqual(
                    translations[language].title,
                    f"SunsetCam №{capture.pk} — {title}",
                )

                self.assertEqual(
                    expected.rsplit("\n\n", 1)[1],
                    content.rsplit("\n\n", 1)[1],
                )

        post.refresh_from_db()

        self.assertEqual(
            post.content,
            translations["en"].content,
        )


    def test_night_slot_has_localized_0230_titles(self):
        self.capture_type = SunsetCamCapture.CAPTURE_NIGHT_0230

        post, created = self.publish(
            when=self.now.replace(hour=2, minute=30)
        )

        self.assertTrue(created)

        capture = SunsetCamCapture.objects.get(post=post)

        expected = {
            "en": "2:30 AM on the Río Paraná 🌙",
            "es": "02:30 a orillas del río Paraná 🌙",
            "pt": "02h30 às margens do rio Paraná 🌙",
        }

        for language, title in expected.items():
            with self.subTest(language=language):
                translated = FeedPostTranslation.objects.get(
                    post=post,
                    language=language,
                )
                self.assertEqual(
                    translated.title,
                    f"SunsetCam №{capture.pk} — {title}",
                )

        post.refresh_from_db()

        self.assertEqual(
            post.title,
            f"SunsetCam №{capture.pk} — {expected['en']}",
        )

        self.assertEqual(post.hashtags.count(), 6)

    def test_duplicate_capture_is_unchanged(self):
        post, created = self.publish()
        self.assertTrue(created)

        original = post.content

        before = (
            FeedPost.objects.count(),
            SunsetCamCapture.objects.count(),
            FeedPostMedia.objects.count(),
            FeedPostTranslation.objects.count(),
        )

        repeated, created = self.publish()

        self.assertFalse(created)
        self.assertEqual(repeated.pk, post.pk)
        self.assertEqual(repeated.content, original)

        after = (
            FeedPost.objects.count(),
            SunsetCamCapture.objects.count(),
            FeedPostMedia.objects.count(),
            FeedPostTranslation.objects.count(),
        )

        self.assertEqual(before, after)

    def test_non_platform_account_has_no_cta(self):
        self.profile.is_platform_account = False
        self.profile.save(
            update_fields=["is_platform_account"],
        )

        post, created = self.publish()
        self.assertTrue(created)

        post.refresh_from_db()

        self.assertEqual(
            post.content,
            CAPTURE_COPY[self.capture_type]["en"][1],
        )

        for translation in FeedPostTranslation.objects.filter(
            post=post,
        ):
            self.assertEqual(
                translation.content,
                CAPTURE_COPY[self.capture_type][
                    translation.language
                ][1],
            )

    def test_historical_publication_unchanged(self):
        historical = FeedPost.objects.create(
            user=self.user,
            title="Historical SunsetCam capture",
            content="Original historical caption",
            is_public=True,
        )

        SunsetCamCapture.objects.create(
            local_date=(self.now - timedelta(days=1)).date(),
            capture_type=self.capture_type,
            post=historical,
        )

        post, created = self.publish()
        self.assertTrue(created)
        self.assertNotEqual(post.pk, historical.pk)

        historical.refresh_from_db()

        self.assertEqual(
            historical.content,
            "Original historical caption",
        )

        self.assertEqual(
            historical.title,
            "Historical SunsetCam capture",
        )



    def test_every_capture_has_exactly_six_hashtags(self):
        from auctions.hashtags import extract_hashtag_names

        common = {
            "sunsetcam", "livesunsetcam", "encarnacion",
            "paraguay", "paranariver",
        }

        for capture_type in CAPTURE_COPY:
            with self.subTest(capture_type=capture_type):
                self.capture_type = capture_type
                post, created = self.publish()
                self.assertTrue(created)

                actual = set(
                    post.hashtags.values_list("name", flat=True)
                )

                self.assertEqual(len(actual), 6)
                self.assertTrue(common.issubset(actual))

                self.assertEqual(
                    set(extract_hashtag_names(
                        post.title + " " + post.content
                    )),
                    actual,
                )

                for translation in post.translations.all():
                    self.assertEqual(
                        set(extract_hashtag_names(
                            translation.title + " "
                            + translation.content
                        )),
                        actual,
                    )

                self.assertNotIn("#", post.title)

        self.capture_type = SunsetCamCapture.CAPTURE_NIGHT_0230
        repeated, created = self.publish()
        self.assertFalse(created)
        self.assertEqual(
            SunsetCamCapture.objects.filter(
                local_date=self.now.date(),
                capture_type=self.capture_type,
            ).count(),
            1,
        )

    def test_seventh_translated_hashtag_is_rejected(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError

        self.capture_type = SunsetCamCapture.CAPTURE_NIGHT_0230
        copy = dict(CAPTURE_COPY[self.capture_type])
        title, content = copy["es"]
        copy["es"] = (title, content + " #overflow")

        with patch.dict(
            CAPTURE_COPY, {self.capture_type: copy}
        ):
            with self.assertRaises(ValidationError):
                self.publish()

        self.assertEqual(SunsetCamCapture.objects.count(), 0)
        self.assertEqual(FeedPost.objects.count(), 0)

    def test_night_slot_uses_local_time_without_solar_lookup(self):
        from unittest.mock import patch

        with patch.object(
            self.command,
            "_get_today_solar_times",
            side_effect=AssertionError("Unexpected solar lookup"),
        ):
            for minute in range(29, 36):
                moment = self.now.replace(hour=2, minute=minute)
                expected = (
                    [SunsetCamCapture.CAPTURE_NIGHT_0230]
                    if 30 <= minute <= 34 else []
                )
                self.assertEqual(
                    self.command._due_capture_types(moment),
                    expected,
                )


class SunsetCamPostLayoutIntegrationTests(SunsetCamCTAIntegrationTests):
    """Verify WP03.2 against actual database-backed publications."""

    def assert_layout(self, response):
        self.assertEqual(response.status_code, 200)

        html = response.content.decode()

        media = html.index('class="feed-image"')
        marketing = html.index('class="post-marketing-suffix"')
        hashtags = html.index('class="post-tags"', marketing)

        self.assertLess(media, marketing)
        self.assertLess(marketing, hashtags)

        self.assertEqual(
            html.count('class="post-marketing-suffix"'), 1
        )
        self.assertNotIn('class="feed-inline-tags"', html)

    def test_public_profile_marketing_layout(self):
        from django.urls import reverse

        post, created = self.publish()
        self.assertTrue(created)

        original = post.content

        url = reverse(
            "public_profile_root",
            kwargs={"username": self.user.username},
        )

        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                response = self.client.get(
                    url, {"lang": language}
                )
                self.assert_layout(response)

        post.refresh_from_db()
        self.assertEqual(post.content, original)

    def test_pinned_profile_marketing_layout(self):
        from django.urls import reverse

        post, created = self.publish()
        self.assertTrue(created)

        post.is_pinned = True
        post.save(update_fields=["is_pinned"])

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.user.username},
            )
        )

        self.assert_layout(response)

    def test_post_detail_marketing_layout(self):
        from django.urls import reverse

        post, created = self.publish()
        self.assertTrue(created)

        response = self.client.get(
            reverse("post_detail", args=[post.pk])
        )

        self.assert_layout(response)
