"""Regression tests for transactional original post editing."""

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase

from auctions.localization_fingerprint import (
    localization_fingerprint,
)
from auctions.models import FeedPost, FeedPostTranslation
from auctions.original_post_editor import (
    editor_fingerprint,
    original_post_edit_eligible,
    save_original_post,
)


OLD = "https://www.youtube.com/watch?v=BwrEwgg0cDU"
NEW = "https://www.youtube.com/watch?v=FdI41LI5xKA"
OTHER = "https://www.youtube.com/watch?v=M7lc1UVf-VE"


class OriginalPostEditorTests(TestCase):

    def setUp(self):
        self.owner = User.objects.create_user(
            username="KYRA"
        )

        self.post = FeedPost.objects.create(
            user=self.owner,
            title="Original mix",
            content=f"Original caption\n\n{OLD}",
            is_public=True,
            is_paid=False,
        )

    def translation(self, language, caption, url=OLD):
        return FeedPostTranslation.objects.create(
            post=self.post,
            language=language,
            title=f"Localized {language}",
            content=f"{caption}\n\n{url}",
        )

    def save(self, *, content=None, fingerprint=None):
        return save_original_post(
            user=self.owner,
            post_id=self.post.pk,
            data={
                "title": "Updated mix",
                "content": (
                    f"Updated caption\n\n{NEW}"
                    if content is None else content
                ),
            },
            expected_fingerprint=(
                editor_fingerprint(self.post)
                if fingerprint is None else fingerprint
            ),
        )

    def test_eligible_founder_post(self):
        self.assertTrue(
            original_post_edit_eligible(self.post)
        )

    def test_private_post_excluded(self):
        self.post.is_public = False

        self.assertFalse(
            original_post_edit_eligible(self.post)
        )

    def test_paid_post_excluded(self):
        self.post.is_paid = True

        self.assertFalse(
            original_post_edit_eligible(self.post)
        )

    def test_non_founder_excluded(self):
        self.post.user.username = "ordinary_creator"

        self.assertFalse(
            original_post_edit_eligible(self.post)
        )

    def test_original_content_saved(self):
        post_id = self.post.pk

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        self.post.refresh_from_db()

        self.assertEqual(self.post.pk, post_id)
        self.assertEqual(self.post.title, "Updated mix")
        self.assertIn(NEW, self.post.content)

    def test_all_localized_captions_preserved(self):
        rows = [
            self.translation("en", "English caption"),
            self.translation("es", "Texto en español"),
            self.translation("pt", "Legenda portuguesa"),
        ]

        expected = [
            row.content.replace(OLD, NEW)
            for row in rows
        ]

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        for row, caption in zip(rows, expected):
            row.refresh_from_db()
            self.assertEqual(row.content, caption)

    def test_already_corrected_translation_preserved(self):
        row = self.translation(
            "es", "Corrected caption", NEW
        )
        original = row.content

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        row.refresh_from_db()
        self.assertEqual(row.content, original)

    def test_conflicting_translation_rejects_all_changes(self):
        first = self.translation("en", "English")
        second = self.translation(
            "es", "Conflicting caption", OTHER
        )

        before = localization_fingerprint(self.post)

        form, saved = self.save()

        self.assertFalse(saved)
        self.assertTrue(form.errors)

        self.post.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(
            localization_fingerprint(self.post),
            before,
        )

    def test_empty_translation_preserved(self):
        row = FeedPostTranslation.objects.create(
            post=self.post,
            language="pt",
            title="",
            content="",
        )

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        row.refresh_from_db()
        self.assertEqual(row.content, "")

    def test_multiple_media_rejected(self):
        before = localization_fingerprint(self.post)

        form, saved = self.save(
            content=f"{NEW}\n\n{OTHER}"
        )

        self.assertFalse(saved)

        self.post.refresh_from_db()

        self.assertEqual(
            localization_fingerprint(self.post),
            before,
        )

    def test_missing_media_rejected(self):
        form, saved = self.save(
            content="Caption without media"
        )

        self.assertFalse(saved)
        self.assertTrue(form.errors)

    def test_stale_fingerprint_rejected(self):
        with self.assertRaises(ValidationError):
            self.save(fingerprint="obsolete")

    def test_pin_status_preserved(self):
        self.post.is_pinned = True
        self.post.save(update_fields=["is_pinned"])

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        self.post.refresh_from_db()
        self.assertTrue(self.post.is_pinned)

    def test_localization_fingerprint_changes(self):
        before = localization_fingerprint(self.post)

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        self.post.refresh_from_db()

        self.assertNotEqual(
            localization_fingerprint(self.post),
            before,
        )


    def test_localized_image_preserved(self):
        row = self.translation("es", "Localized caption")

        row.image = "feed/translations/editor-fixture.webp"
        row.save(update_fields=["image"])

        image_before = row.image.name

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        row.refresh_from_db()

        self.assertEqual(row.image.name, image_before)
        self.assertIn(NEW, row.content)

    def test_engagement_preserved(self):
        from auctions.models import PostLike, PostComment

        fan = User.objects.create_user(
            username="editor_test_fan"
        )

        like = PostLike.objects.create(
            post=self.post,
            user=fan,
        )

        comment = PostComment.objects.create(
            post=self.post,
            user=fan,
            content="Existing engagement",
        )

        form, saved = self.save()

        self.assertTrue(saved, form.errors)

        like.refresh_from_db()
        comment.refresh_from_db()

        self.assertEqual(like.post_id, self.post.pk)
        self.assertEqual(comment.post_id, self.post.pk)
        self.assertEqual(
            comment.content,
            "Existing engagement",
        )

    def test_duplicate_rendered_media_rejected(self):
        before = localization_fingerprint(self.post)

        content = (
            f"{NEW}\n\n"
            f"[Watch again]({NEW})"
        )

        form, saved = self.save(content=content)

        self.assertFalse(saved)

        self.post.refresh_from_db()

        self.assertEqual(
            localization_fingerprint(self.post),
            before,
        )

    def test_transaction_rolls_back_on_hashtag_failure(self):
        from unittest.mock import patch

        row = self.translation("es", "Original Spanish")

        before = localization_fingerprint(self.post)
        content_before = row.content

        with patch(
            "auctions.original_post_editor.sync_post_hashtags",
            side_effect=RuntimeError("Synthetic test failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.save()

        self.post.refresh_from_db()
        row.refresh_from_db()

        self.assertEqual(row.content, content_before)

        self.assertEqual(
            localization_fingerprint(self.post),
            before,
        )

    def test_manual_hashtag_limit_preserved(self):
        before = localization_fingerprint(self.post)

        form, saved = self.save(
            content=(
                f"{NEW}\n\n"
                "#tag1 #tag2 #tag3 #tag4 "
                "#tag5 #tag6 #tag7"
            )
        )

        self.assertFalse(saved)
        self.assertTrue(form.errors)

        self.post.refresh_from_db()

        self.assertEqual(
            localization_fingerprint(self.post),
            before,
        )


class OriginalPostEditorHTTPTests(TestCase):

    def setUp(self):
        from django.urls import reverse

        self.owner = User.objects.create_user(
            username="KYRA"
        )

        self.post = FeedPost.objects.create(
            user=self.owner,
            title="Original mix",
            content=OLD,
            is_public=True,
            is_paid=False,
        )

        self.client.force_login(self.owner)

        self.url = reverse(
            "translate_post",
            args=[self.post.pk],
        )

    def test_original_tab_available(self):
        response = self.client.get(self.url + "?lang=en")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "?lang=original")

    def test_original_form_loads(self):
        response = self.client.get(
            self.url + "?lang=original"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, OLD)
        self.assertContains(response, "edit_fingerprint")

    def test_original_http_save(self):
        response = self.client.post(
            self.url + "?lang=original",
            {
                "title": "Updated mix",
                "content": NEW,
                "edit_fingerprint": (
                    editor_fingerprint(self.post)
                ),
            },
        )

        self.assertEqual(response.status_code, 302)

        self.post.refresh_from_db()
        self.assertEqual(self.post.content, NEW)

    def test_stale_translation_cannot_restore_old_url(self):
        self.client.get(self.url + "?lang=en")

        fingerprint = editor_fingerprint(self.post)

        response = self.client.post(
            self.url + "?lang=original",
            {
                "title": "Updated mix",
                "content": NEW,
                "edit_fingerprint": fingerprint,
            },
        )

        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            self.url + "?lang=en",
            {
                "title": "Obsolete caption",
                "content": OLD,
                "edit_fingerprint": fingerprint,
            },
        )

        self.assertEqual(response.status_code, 200)

        row = FeedPostTranslation.objects.get(
            post=self.post,
            language="en",
        )

        self.assertIn(NEW, row.content)
        self.assertNotIn(OLD, row.content)

    def test_ineligible_post_has_no_original_tab(self):
        self.post.is_public = False
        self.post.save(update_fields=["is_public"])

        response = self.client.get(
            self.url + "?lang=en"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "?lang=original")

    def test_original_get_does_not_create_translations(self):
        before = FeedPostTranslation.objects.filter(
            post=self.post
        ).count()

        response = self.client.get(
            self.url + "?lang=original"
        )

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            FeedPostTranslation.objects.filter(
                post=self.post
            ).count(),
            before,
        )


    def test_image_change_invalidates_original_form(self):
        row = FeedPostTranslation.objects.create(
            post=self.post,
            language="es",
            content=OLD,
        )

        token = editor_fingerprint(self.post)
        audit_before = localization_fingerprint(self.post)

        row.image = "feed/translations/new-fixture.webp"
        row.save(update_fields=["image", "updated_at"])

        self.assertEqual(
            localization_fingerprint(self.post),
            audit_before,
        )

        self.assertNotEqual(
            editor_fingerprint(self.post),
            token,
        )

        response = self.client.post(
            self.url + "?lang=original",
            {
                "title": "Stale original",
                "content": NEW,
                "edit_fingerprint": token,
            },
        )

        self.assertEqual(response.status_code, 200)

        self.post.refresh_from_db()
        row.refresh_from_db()

        self.assertEqual(self.post.content, OLD)
        self.assertEqual(
            row.image.name,
            "feed/translations/new-fixture.webp",
        )


from django.test import TransactionTestCase


class ConcurrentOriginalEditorTests(TransactionTestCase):

    def test_concurrent_original_and_translation_save(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import close_old_connections
        from django.test import Client
        from django.urls import reverse

        owner = User.objects.create_user(username="KYRA")

        post = FeedPost.objects.create(
            user=owner,
            title="Original mix",
            content=OLD,
            is_public=True,
            is_paid=False,
        )

        FeedPostTranslation.objects.create(
            post=post,
            language="en",
            title="English mix",
            content=OLD,
        )

        token = editor_fingerprint(post)
        url = reverse("translate_post", args=[post.pk])
        barrier = Barrier(2)

        def submit(language, title, content):
            close_old_connections()

            try:
                client = Client()
                client.force_login(
                    User.objects.get(pk=owner.pk)
                )

                barrier.wait(timeout=15)

                response = client.post(
                    url + "?lang=" + language,
                    {
                        "title": title,
                        "content": content,
                        "edit_fingerprint": token,
                    },
                )

                return language, response.status_code

            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                submit, "original", "Updated mix", NEW
            )
            second = pool.submit(
                submit, "en", "Updated English", OLD
            )

            results = dict([
                first.result(timeout=30),
                second.result(timeout=30),
            ])

        self.assertEqual(
            sorted(results.values()),
            [200, 302],
        )

        post.refresh_from_db()

        row = FeedPostTranslation.objects.get(
            post=post,
            language="en",
        )

        if results["original"] == 302:
            self.assertEqual(post.content, NEW)
            self.assertIn(NEW, row.content)
        else:
            self.assertEqual(post.content, OLD)
            self.assertEqual(row.title, "Updated English")
            self.assertEqual(row.content, OLD)
