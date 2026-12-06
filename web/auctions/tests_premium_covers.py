"""Regression contract for independent premium marketing covers."""

from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import get_template, render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from PIL import Image

from auctions.models import (
    FeedPost,
    FeedPostMedia,
    FeedPostTranslation,
    PremiumPostCover,
)
from auctions.premium_cover_forms import PremiumPostCoverForm
from auctions.premium_covers import (
    premium_cover_eligible,
    premium_cover_presentation,
    premium_cover_text,
)
from auctions.templatetags.premium_cover import (
    has_premium_multimedia,
)


class PremiumCoverTests(TestCase):

    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)

        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

        User = get_user_model()

        self.owner = User.objects.create_user(
            username="premium_cover_owner",
            password="test-password",
        )

        self.customer = User.objects.create_user(
            username="premium_cover_customer",
            password="test-password",
        )

        self.post = FeedPost.objects.create(
            user=self.owner,
            title="Original product",
            content="Original product description",
            is_public=True,
            is_paid=True,
            unlock_price=50,
        )

        self.media = FeedPostMedia.objects.create(
            post=self.post,
            media_type="audio",
            file="feed/media/private-test-audio.mp3",
        )

        self.url = reverse(
            "translate_post",
            args=[self.post.pk],
        ) + "?lang=en"

        self.client.force_login(self.owner)

    def artwork(self):
        buffer = BytesIO()

        Image.new(
            "RGB",
            (300, 450),
            "purple",
        ).save(buffer, format="PNG")

        return SimpleUploadedFile(
            "artwork.png",
            buffer.getvalue(),
            content_type="image/png",
        )

    def payload(self, artwork=True):
        data = {
            "premium_cover_action": "save",
            "public_artwork_consent": "on",
            "show_text": "on",
            "text_position": "bottom",
            "title_size": "56",
            "artwork_zoom": "100",
            "artwork_position_x": "50",
            "artwork_position_y": "50",
            "title_en": "Midnight Sessions",
            "title_es": "Sesiones de medianoche",
            "title_pt": "Sessoes da meia-noite",
            "subtitle_en": "Exclusive music",
            "subtitle_es": "Musica exclusiva",
            "subtitle_pt": "",
        }

        if artwork:
            data["artwork"] = self.artwork()

        return data

    def create_cover(self):
        form = PremiumPostCoverForm(
            data=self.payload(False),
            files={"artwork": self.artwork()},
            instance=PremiumPostCover(post=self.post),
        )

        self.assertTrue(form.is_valid(), form.errors)

        return form.save()

    def test_all_three_premium_media_types_eligible(self):
        for media_type in ("audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])
                self.assertTrue(premium_cover_eligible(self.post))

    def test_free_post_not_eligible(self):
        self.post.is_paid = False
        self.assertFalse(premium_cover_eligible(self.post))

    def test_inactive_media_not_eligible(self):
        self.media.is_active = False
        self.media.save(update_fields=["is_active"])
        self.assertFalse(premium_cover_eligible(self.post))

    def test_image_only_post_eligible(self):
        self.media.media_type = "image"
        self.media.save(update_fields=["media_type"])
        self.assertTrue(premium_cover_eligible(self.post))

    def test_mixed_gallery_locked_multimedia_protection(self):
        FeedPostMedia.objects.create(
            post=self.post,
            media_type="image",
            file="feed/media/private-test-image.webp",
        )

        self.assertTrue(premium_cover_eligible(self.post))
        self.assertTrue(has_premium_multimedia(self.post))

    def test_no_cover_returns_no_presentation(self):
        self.assertIsNone(
            premium_cover_presentation(self.post, "en")
        )

    def test_upload_normalizes_artwork_to_webp(self):
        cover = self.create_cover()

        self.assertTrue(
            cover.artwork.name.startswith("feed/premium_covers/")
        )

        self.assertTrue(cover.artwork.name.endswith(".webp"))

        with cover.artwork.open("rb") as artwork:
            with Image.open(artwork) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertEqual(image.size, (300, 450))

    def test_invalid_artwork_rejected(self):
        form = PremiumPostCoverForm(
            data=self.payload(False),
            files={
                "artwork": SimpleUploadedFile(
                    "invalid.png",
                    b"not an image",
                    content_type="image/png",
                ),
            },
            instance=PremiumPostCover(post=self.post),
        )

        self.assertFalse(form.is_valid())
        self.assertIn("artwork", form.errors)

    def test_new_artwork_requires_public_consent(self):
        data = self.payload(False)
        data.pop("public_artwork_consent")

        form = PremiumPostCoverForm(
            data=data,
            files={"artwork": self.artwork()},
            instance=PremiumPostCover(post=self.post),
        )

        self.assertFalse(form.is_valid())
        self.assertIn("public_artwork_consent", form.errors)

    def test_missing_initial_artwork_rejected(self):
        form = PremiumPostCoverForm(
            data=self.payload(False),
            instance=PremiumPostCover(post=self.post),
        )

        self.assertFalse(form.is_valid())
        self.assertIn("artwork", form.errors)

    def test_invalid_positioning_rejected(self):
        for field, value in (
            ("artwork_zoom", 301),
            ("artwork_position_x", 101),
            ("artwork_position_y", -1),
            ("title_size", 97),
            ("text_position", "invalid"),
        ):
            with self.subTest(field=field):
                data = self.payload(False)
                data[field] = value

                form = PremiumPostCoverForm(
                    data=data,
                    files={"artwork": self.artwork()},
                    instance=PremiumPostCover(post=self.post),
                )

                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_localized_text_and_english_fallback(self):
        cover = self.create_cover()

        self.assertEqual(
            premium_cover_text(cover, "es")["title"],
            "Sesiones de medianoche",
        )

        self.assertEqual(
            premium_cover_text(cover, "pt-BR")["subtitle"],
            "Exclusive music",
        )

        self.assertEqual(
            premium_cover_text(cover, "unsupported")["title"],
            "Midnight Sessions",
        )

    def test_artwork_only_hides_all_overlay_text(self):
        cover = self.create_cover()
        cover.show_text = False

        self.assertEqual(
            premium_cover_text(cover, "es"),
            {"title": "", "subtitle": ""},
        )

    def test_shared_artwork_across_languages(self):
        self.create_cover()
        self.post.refresh_from_db()

        urls = {
            premium_cover_presentation(
                self.post,
                language,
            )["artwork_url"]
            for language in ("en", "es", "pt")
        }

        self.assertEqual(len(urls), 1)

    def test_owner_can_save_cover(self):
        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

    def test_customer_cannot_create_cover(self):
        self.client.force_login(self.customer)

        response = self.client.post(self.url, self.payload())

        self.assertIn(response.status_code, (302, 403, 404))
        self.assertFalse(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

    def test_text_only_update_preserves_artwork(self):
        cover = self.create_cover()
        original = cover.artwork.name

        data = self.payload(False)
        data["title_es"] = "Nuevo titulo"
        data.pop("public_artwork_consent")

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 302)

        cover.refresh_from_db()

        self.assertEqual(cover.artwork.name, original)
        self.assertEqual(cover.title_es, "Nuevo titulo")

    def test_owner_can_replace_artwork(self):
        cover = self.create_cover()
        original = cover.artwork.name

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 302)

        cover.refresh_from_db()

        self.assertNotEqual(cover.artwork.name, original)

    def test_cover_save_preserves_original_post_and_translation(self):
        translation = FeedPostTranslation.objects.create(
            post=self.post,
            language="en",
            title="Existing translated title",
            content="Existing translated description",
        )

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 302)

        self.post.refresh_from_db()
        self.media.refresh_from_db()
        translation.refresh_from_db()

        self.assertEqual(self.post.title, "Original product")
        self.assertEqual(self.post.unlock_price, 50)
        self.assertTrue(self.post.is_paid)

        self.assertEqual(
            self.media.file.name,
            "feed/media/private-test-audio.mp3",
        )

        self.assertEqual(
            translation.content,
            "Existing translated description",
        )

    def test_owner_can_remove_cover(self):
        self.create_cover()

        response = self.client.post(
            self.url,
            {"premium_cover_action": "remove"},
        )

        self.assertEqual(response.status_code, 302)

        self.assertFalse(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

        self.assertTrue(
            FeedPostMedia.objects.filter(pk=self.media.pk).exists()
        )

    def test_get_cannot_remove_cover(self):
        self.create_cover()

        self.client.get(
            self.url + "&premium_cover_action=remove"
        )

        self.assertTrue(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

    def test_customer_cannot_remove_cover(self):
        self.create_cover()
        self.client.force_login(self.customer)

        self.client.post(
            self.url,
            {"premium_cover_action": "remove"},
        )

        self.assertTrue(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

    def test_cover_submission_requires_csrf(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        response = client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 403)

        self.assertFalse(
            PremiumPostCover.objects.filter(post=self.post).exists()
        )

    def test_marketing_template_does_not_expose_original(self):
        self.create_cover()
        self.post.refresh_from_db()

        presentation = premium_cover_presentation(
            self.post,
            "es",
        )

        html = render_to_string(
            "auctions/includes/_premium_cover.html",
            {
                "post": self.post,
                "premium_cover": presentation,
            },
        )

        self.assertIn("Sesiones de medianoche", html)
        self.assertIn(presentation["artwork_url"], html)
        self.assertNotIn(self.media.file.url, html)

    def test_locked_placeholder_does_not_expose_original(self):
        html = render_to_string(
            "auctions/includes/_premium_media_placeholder.html",
            {"post": self.post},
        )

        self.assertNotIn(self.media.file.url, html)

    def test_overlay_text_is_html_escaped(self):
        cover = self.create_cover()
        cover.title_en = "<script>alert(1)</script>"
        cover.save(update_fields=["title_en"])

        self.post.refresh_from_db()

        html = render_to_string(
            "auctions/includes/_premium_cover.html",
            {
                "post": self.post,
                "premium_cover": premium_cover_presentation(
                    self.post,
                    "en",
                ),
            },
        )

        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_authorized_media_retains_existing_controls(self):
        for media_type in ("audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                with override("en"):
                    html = render_to_string(
                        "auctions/includes/_post_media.html",
                        {"post": self.post},
                    )

                self.assertIn(
                    f"feed-{media_type}-trigger",
                    html,
                )

                self.assertIn(self.media.file.url, html)

    def test_all_modified_templates_compile(self):
        for template in (
            "auctions/translate_post.html",
            "auctions/includes/_premium_cover_designer.html",
            "auctions/includes/_premium_cover.html",
            "auctions/includes/_premium_media_placeholder.html",
            "auctions/includes/_post_media.html",
            "auctions/includes/_feed_post.html",
            "auctions/public_profile.html",
            "auctions/post_detail.html",
        ):
            with self.subTest(template=template):
                self.assertIsNotNone(get_template(template))


    def assert_http_locked_cover(self, media_type):
        self.media.media_type = media_type
        self.media.save(update_fields=["media_type"])

        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, "fanz-premium-cover")
        self.assertContains(response, "locked-post-card")
        self.assertNotContains(response, self.media.file.url)

    def test_http_locked_audio_cover(self):
        self.assert_http_locked_cover("audio")

    def test_http_locked_video_cover(self):
        self.assert_http_locked_cover("video")

    def test_http_locked_pdf_cover(self):
        self.assert_http_locked_cover("pdf")

    def test_http_locked_no_cover_preserves_unlock(self):
        self.client.force_login(self.customer)

        for media_type in ("audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(
                    reverse("post_detail", args=[self.post.pk])
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    "fanz-premium-media-placeholder",
                )
                self.assertContains(response, "locked-post-card")
                self.assertNotContains(
                    response,
                    self.media.file.url,
                )

    def test_http_owner_can_access_original_with_cover(self):
        cover = self.create_cover()

        for media_type in ("audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(
                    reverse("post_detail", args=[self.post.pk])
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, cover.artwork.url)
                self.assertContains(
                    response,
                    self.media.file.url,
                )
                self.assertNotContains(
                    response,
                    "locked-post-card",
                )

    def test_http_mixed_gallery_hides_originals(self):
        image = FeedPostMedia.objects.create(
            post=self.post,
            media_type="image",
            file="feed/media/private-mixed-image.webp",
        )

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "fanz-premium-media-placeholder",
        )
        self.assertNotContains(response, self.media.file.url)
        self.assertNotContains(response, image.file.url)

    def test_http_cover_removal_restores_placeholder(self):
        cover = self.create_cover()
        original_cover_url = cover.artwork.url

        response = self.client.post(
            self.url,
            {"premium_cover_action": "remove"},
        )

        self.assertEqual(response.status_code, 302)

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, original_cover_url)
        self.assertContains(
            response,
            "fanz-premium-media-placeholder",
        )
        self.assertNotContains(response, self.media.file.url)

    def test_http_customer_cannot_replace_existing_cover(self):
        cover = self.create_cover()
        original_name = cover.artwork.name
        original_title = cover.title_en

        self.client.force_login(self.customer)

        data = self.payload()
        data["title_en"] = "Unauthorized replacement"

        self.client.post(self.url, data)

        cover.refresh_from_db()

        self.assertEqual(cover.artwork.name, original_name)
        self.assertEqual(cover.title_en, original_title)

    def test_http_cover_editor_visible_to_owner(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="pc-cover-form"')
        self.assertContains(response, 'id="pc-preview"')

    def test_http_free_post_has_no_cover_designer(self):
        self.post.is_paid = False
        self.post.save(update_fields=["is_paid"])

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="pc-cover-form"')

    def test_http_free_post_rejects_cover_submission(self):
        self.post.is_paid = False
        self.post.save(update_fields=["is_paid"])

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            PremiumPostCover.objects.filter(
                post=self.post,
            ).exists()
        )


    def test_legacy_image_post_cover_eligible(self):
        self.media.delete()

        self.post.image = "feed/legacy-test-image.webp"
        self.post.save(update_fields=["image"])

        self.assertTrue(premium_cover_eligible(self.post))

    def test_http_eight_image_collection_custom_cover(self):
        self.media.delete()

        originals = []

        for index in range(8):
            media = FeedPostMedia.objects.create(
                post=self.post,
                media_type="image",
                file=f"feed/media/protected-{index}.webp",
            )
            originals.append(media.file.url)

        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, "locked-post-card")

        for original in originals:
            self.assertNotContains(response, original)

        self.assertEqual(self.post.media.count(), 8)

    def test_cover_branding_uses_display_name(self):
        from auctions.premium_covers import (
            premium_cover_brand,
            premium_cover_heading,
        )

        profile = self.owner.profile
        profile.display_name = "Wild Bill"
        profile.save(update_fields=["display_name"])

        self.assertEqual(
            premium_cover_brand(self.post),
            "Wild Bill",
        )

        self.assertEqual(
            premium_cover_heading(
                self.post, "Nature Guide", "en"
            ),
            "Wild Bill's Nature Guide",
        )

        self.assertEqual(
            premium_cover_heading(
                self.post, "Guia natural", "pt"
            ),
            "Guia natural de Wild Bill",
        )

    def test_cover_footer_uses_account_username(self):
        self.create_cover()
        self.post.refresh_from_db()

        html = render_to_string(
            "auctions/includes/_premium_cover.html",
            {
                "post": self.post,
                "premium_cover": premium_cover_presentation(
                    self.post, "en"
                ),
            },
        )

        self.assertIn(
            f"Fanz.to/{self.owner.username}",
            html,
        )

    def test_http_image_cover_does_not_change_gallery(self):
        self.media.media_type = "image"
        self.media.save(update_fields=["media_type"])

        self.create_cover()

        response = self.client.post(
            self.url,
            {"premium_cover_action": "remove"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.post.media.count(), 1)

        self.media.refresh_from_db()
        self.assertEqual(self.media.media_type, "image")


    def grant_purchase(self):
        from auctions.models import PostUnlock

        return PostUnlock.objects.create(
            post=self.post,
            user=self.customer,
            price_paid=50,
        )

    def test_http_existing_purchaser_retains_access(self):
        purchase = self.grant_purchase()
        cover = self.create_cover()

        self.client.force_login(self.customer)

        for media_type in ("image", "audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(
                    reverse("post_detail", args=[self.post.pk])
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, cover.artwork.url)
                self.assertContains(response, self.media.file.url)
                self.assertNotContains(response, "locked-post-card")

        purchase.refresh_from_db()
        self.assertEqual(purchase.price_paid, 50)

    def test_cover_replacement_preserves_existing_purchase(self):
        from auctions.models import PostUnlock

        purchase = self.grant_purchase()
        cover = self.create_cover()

        original_artwork = cover.artwork.name

        response = self.client.post(
            self.url,
            self.payload(),
        )

        self.assertEqual(response.status_code, 302)

        cover.refresh_from_db()
        purchase.refresh_from_db()

        self.assertNotEqual(
            cover.artwork.name,
            original_artwork,
        )

        self.assertEqual(purchase.price_paid, 50)

        self.assertEqual(
            PostUnlock.objects.filter(
                post=self.post,
                user=self.customer,
            ).count(),
            1,
        )

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, self.media.file.url)

    def test_cover_removal_preserves_existing_purchase(self):
        purchase = self.grant_purchase()
        cover = self.create_cover()

        artwork_url = cover.artwork.url

        response = self.client.post(
            self.url,
            {"premium_cover_action": "remove"},
        )

        self.assertEqual(response.status_code, 302)

        purchase.refresh_from_db()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, artwork_url)
        self.assertContains(response, self.media.file.url)
        self.assertNotContains(response, "locked-post-card")

    def test_http_locked_profile_displays_cover_only(self):
        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertNotContains(response, self.media.file.url)

    def test_http_pinned_profile_displays_cover_only(self):
        self.post.is_pinned = True
        self.post.save(update_fields=["is_pinned"])

        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertNotContains(response, self.media.file.url)

    def test_http_purchaser_profile_retains_media_access(self):
        self.grant_purchase()
        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, self.media.file.url)

    def test_http_owner_profile_retains_media_access(self):
        cover = self.create_cover()

        response = self.client.get(
            reverse(
                "public_profile_root",
                kwargs={"username": self.owner.username},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, self.media.file.url)

    def test_premium_cover_does_not_enable_community_discovery(self):
        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(reverse("feed_home"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, cover.artwork.url)
        self.assertNotContains(response, self.media.file.url)

    def test_public_premium_hashtag_displays_cover_only(self):
        from auctions.models import Hashtag

        tag, _ = Hashtag.objects.get_or_create(
            name="premiumcoverregression",
        )

        self.post.hashtags.add(tag)
        cover = self.create_cover()

        url = reverse(
            "hashtag_feed",
            args=[tag.name],
        )

        for media_type in ("image", "audio", "video", "pdf"):
            self.media.media_type = media_type
            self.media.save(update_fields=["media_type"])

            for anonymous in (True, False):
                with self.subTest(
                    media_type=media_type,
                    anonymous=anonymous,
                ):
                    self.client.logout()

                    if not anonymous:
                        self.client.force_login(self.customer)

                    response = self.client.get(url)

                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, cover.artwork.url)
                    self.assertContains(response, "locked-post-card")
                    self.assertNotContains(response, self.media.file.url)

    def test_private_premium_hashtag_remains_hidden(self):
        from auctions.models import Hashtag

        tag, _ = Hashtag.objects.get_or_create(
            name="privatepremiumregression",
        )

        self.post.hashtags.add(tag)
        cover = self.create_cover()

        self.post.is_public = False
        self.post.save(update_fields=["is_public"])

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("hashtag_feed", args=[tag.name])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, cover.artwork.url)
        self.assertNotContains(response, self.media.file.url)

    def test_premium_hashtag_existing_purchaser_access(self):
        from auctions.models import Hashtag

        tag, _ = Hashtag.objects.get_or_create(
            name="purchasedpremiumregression",
        )

        self.post.hashtags.add(tag)
        cover = self.create_cover()
        purchase = self.grant_purchase()

        self.client.force_login(self.customer)

        for media_type in ("image", "audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(
                    reverse("hashtag_feed", args=[tag.name])
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, cover.artwork.url)
                self.assertContains(response, self.media.file.url)
                self.assertNotContains(response, "locked-post-card")

        purchase.refresh_from_db()
        self.assertEqual(purchase.price_paid, 50)

    def test_premium_hashtag_owner_access(self):
        from auctions.models import Hashtag

        tag, _ = Hashtag.objects.get_or_create(
            name="ownerpremiumregression",
        )

        self.post.hashtags.add(tag)
        cover = self.create_cover()

        self.client.force_login(self.owner)

        response = self.client.get(
            reverse("hashtag_feed", args=[tag.name])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, self.media.file.url)
        self.assertNotContains(response, "locked-post-card")

    def test_premium_hashtag_without_cover_hides_multimedia(self):
        from auctions.models import Hashtag

        tag, _ = Hashtag.objects.get_or_create(
            name="nocoverpremiumregression",
        )

        self.post.hashtags.add(tag)

        self.client.force_login(self.customer)

        for media_type in ("audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(
                    reverse("hashtag_feed", args=[tag.name])
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "locked-post-card")
                self.assertNotContains(response, self.media.file.url)

    def test_http_eight_image_purchase_retains_full_gallery(self):
        self.media.delete()

        originals = []

        for index in range(8):
            media = FeedPostMedia.objects.create(
                post=self.post,
                media_type="image",
                file=f"feed/media/purchased-gallery-{index}.webp",
            )

            originals.append(media.file.url)

        cover = self.create_cover()
        self.grant_purchase()

        self.client.force_login(self.customer)

        response = self.client.get(
            reverse("post_detail", args=[self.post.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)

        for original in originals:
            self.assertContains(response, original)

        self.assertEqual(self.post.media.count(), 8)

    def test_blank_display_name_falls_back_to_username(self):
        from auctions.premium_covers import premium_cover_brand

        profile = self.owner.profile
        profile.display_name = ""
        profile.save(update_fields=["display_name"])

        self.assertEqual(
            premium_cover_brand(self.post),
            self.owner.username,
        )



    def commercial_discovery_url(self):
        from auctions.models import (
            DiscoveryHub,
            DiscoveryHubTranslation,
            Hashtag,
        )

        tag, _ = Hashtag.objects.get_or_create(
            name="premiumcommercehub",
        )

        self.post.hashtags.add(tag)

        hub = DiscoveryHub.objects.create(
            hashtag=tag.name,
            slug="premium-commerce-hub",
            title="Premium Commerce",
            is_active=True,
        )

        DiscoveryHubTranslation.objects.create(
            hub=hub,
            language="en",
            title="Premium Commerce",
            template_name="default",
            is_active=True,
        )

        return reverse(
            "discovery_hub_detail",
            args=[hub.slug],
        ) + "?lang=en"

    def test_discovery_hub_anonymous_locked(self):
        url = self.commercial_discovery_url()
        cover = self.create_cover()

        self.client.logout()

        for media_type in ("image", "audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, cover.artwork.url)
                self.assertContains(response, "locked-post-card")
                self.assertNotContains(response, self.media.file.url)

    def test_discovery_hub_customer_locked(self):
        url = self.commercial_discovery_url()
        cover = self.create_cover()

        self.client.force_login(self.customer)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, "locked-post-card")
        self.assertNotContains(response, self.media.file.url)

    def test_discovery_hub_purchaser_access(self):
        url = self.commercial_discovery_url()
        cover = self.create_cover()
        purchase = self.grant_purchase()

        self.client.force_login(self.customer)

        for media_type in ("image", "audio", "video", "pdf"):
            with self.subTest(media_type=media_type):
                self.media.media_type = media_type
                self.media.save(update_fields=["media_type"])

                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, cover.artwork.url)
                self.assertContains(response, self.media.file.url)
                self.assertNotContains(response, "locked-post-card")

        purchase.refresh_from_db()
        self.assertEqual(purchase.price_paid, 50)

    def test_discovery_hub_owner_access(self):
        url = self.commercial_discovery_url()
        cover = self.create_cover()

        self.client.force_login(self.owner)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cover.artwork.url)
        self.assertContains(response, self.media.file.url)
        self.assertNotContains(response, "locked-post-card")

    def test_discovery_hub_private_premium_hidden(self):
        url = self.commercial_discovery_url()
        cover = self.create_cover()

        self.post.is_public = False
        self.post.save(update_fields=["is_public"])

        self.client.force_login(self.customer)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, cover.artwork.url)
        self.assertNotContains(response, self.media.file.url)
