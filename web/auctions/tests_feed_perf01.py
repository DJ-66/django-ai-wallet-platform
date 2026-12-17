"""Focused FEED-PERF-01 tests; use only an isolated Django test database."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models import Case, IntegerField, Q, Value, When
from django.test import TestCase
from django.utils import timezone

from businesses.models import BusinessListing, BusinessUpdate

from .community_feed import PAGE_SIZE, build_community_page
from .event_visibility import public_event_visibility_q
from .models import Event, FeedPost, FeedPostTranslation
from .services import prepare_feed_posts


class CommunityFeedPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.dj = User.objects.create_user(username="DJ")
        cls.member = User.objects.create_user(username="feed-perf-member")
        cls.now = timezone.now()
        cls.business = BusinessListing.objects.create(
            name="Pagination Test Business", industry="services", owner=cls.member,
        )

        # All these posts share a timestamp to exercise the deterministic ID
        # tie-breaker, including ties between posts, updates and events.
        cls.posts = [
            cls.make_post(f"Post {i}", cls.now)
            for i in range(23)
        ]
        cls.pin = cls.make_post(
            "Old DJ pin", cls.now - timedelta(days=7), user=cls.dj, is_pinned=True,
        )
        cls.update = BusinessUpdate.objects.create(
            business=cls.business, author=cls.member, title="Update",
            body="Update text", scheduled_for=cls.now,
        )
        BusinessUpdate.objects.filter(pk=cls.update.pk).update(created_at=cls.now)
        cls.event = Event.objects.create(
            creator=cls.member, business=cls.business, title="Event",
            description="Event text", start_at=cls.now + timedelta(hours=1),
        )
        Event.objects.filter(pk=cls.event.pk).update(created_at=cls.now)

        # These must not appear, regardless of cursor position.
        cls.make_post("Private", cls.now, is_public=False)
        cls.make_post("Paid", cls.now, is_paid=True)
        cls.make_post("Deleted", cls.now, deleted_at=cls.now)
        cls.make_post("Old non-DJ pin", cls.now - timedelta(days=7), is_pinned=True)
        cls.make_post("https://www.youtube.com/watch?v=dQw4w9WgXcQ", cls.now)
        Event.objects.create(
            creator=cls.member, title="Cancelled", description="No",
            start_at=cls.now + timedelta(hours=1), is_cancelled=True,
        )
        BusinessUpdate.objects.create(
            business=cls.business, author=cls.member, title="Future", body="No",
            scheduled_for=cls.now + timedelta(days=1),
        )
        for lang, title in (("es", "Título"), ("pt", "Título PT")):
            FeedPostTranslation.objects.create(
                post=cls.pin, language=lang, title=title, content=f"Texto {lang}",
            )

    @classmethod
    def make_post(cls, content, created_at, user=None, **kwargs):
        post = FeedPost.objects.create(
            user=user or cls.member, content=content, **kwargs,
        )
        FeedPost.all_objects.filter(pk=post.pk).update(created_at=created_at)
        return post

    def streams(self):
        cutoff = self.now - timedelta(days=4)
        posts = FeedPost.objects.filter(
            Q(is_public=True, is_paid=False, created_at__gte=cutoff)
            | Q(is_pinned=True, user__username__iexact="DJ",
                is_public=True, is_paid=False, deleted_at__isnull=True)
        ).annotate(
            community_pin_rank=Case(
                When(is_pinned=True, user__username__iexact="DJ", then=Value(1)),
                default=Value(0), output_field=IntegerField(),
            )
        )
        updates = BusinessUpdate.objects.filter(
            is_published=True, scheduled_for__gte=cutoff, scheduled_for__lte=self.now,
        ).select_related("business", "author")
        events = Event.objects.filter(
            public_event_visibility_q(self.now),
        ).select_related("creator", "business")
        return posts, updates, events

    def page(self, cursor=None, language="en"):
        return build_community_page(*self.streams(), language=language, cursor=cursor)

    @staticmethod
    def identities(items):
        return [(item["item_type"], item["object"].pk) for item in items]

    def test_all_mixed_pages_no_duplicates_or_omissions(self):
        first, cursor, continued = self.page()
        self.assertEqual(len(first), PAGE_SIZE)
        self.assertFalse(continued)
        second, cursor, continued = self.page(cursor)
        self.assertEqual(len(second), PAGE_SIZE)
        self.assertTrue(continued)
        third, cursor, continued = self.page(cursor)
        self.assertEqual(len(third), 6)
        self.assertIsNone(cursor)
        expected = (
            [("post", self.pin.pk)]
            + [("post", post.pk) for post in reversed(self.posts)]
            + [("business_update", self.update.pk), ("event", self.event.pk)]
        )
        self.assertEqual(self.identities(first + second + third), expected)

    def test_post_preparation_bounded_to_visible_page(self):
        sizes = []

        def checked_prepare(queryset, language):
            sizes.append(queryset.count())
            return prepare_feed_posts(queryset, language=language)

        with patch("auctions.community_feed.prepare_feed_posts", checked_prepare):
            _, cursor, _ = self.page()
            _, cursor, _ = self.page(cursor)
            self.page(cursor)
        self.assertEqual(sizes, [10, 10, 4])

    def test_newer_post_does_not_shift_next_page(self):
        first, cursor, _ = self.page()
        newer = self.make_post("New post", self.now + timedelta(seconds=1))
        second, _, _ = self.page(cursor)
        self.assertFalse(set(self.identities(first)) & set(self.identities(second)))
        self.assertNotIn(("post", newer.pk), self.identities(second))
        newest, _, _ = self.page()
        self.assertIn(("post", newer.pk), self.identities(newest))

    def test_localized_fields_prepared_in_each_language(self):
        for lang, display in (("en", "Old DJ pin"), ("es", "Texto es"), ("pt", "Texto pt")):
            with self.subTest(lang=lang):
                items, _, _ = self.page(language=lang)
                self.assertEqual(items[0]["object"].pk, self.pin.pk)
                self.assertEqual(items[0]["object"].display_content, display)

    def test_invalid_cursor_falls_back_to_first_page(self):
        first, _, _ = self.page()
        items, _, continued = self.page("invalid-cursor")
        self.assertEqual(self.identities(first), self.identities(items))
        self.assertFalse(continued)

    def test_empty_feed(self):
        posts, updates, events = self.streams()
        self.assertEqual(
            build_community_page(posts.none(), updates.none(), events.none(), language="en"),
            ([], None, False),
        )
