from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.utils import timezone

from .models import FeedPost, PostLike
from .profile_feed import PROFILE_FEED_PAGE_SIZE, build_profile_feed
from .views import visible_posts_for_viewer


class ProfileFeedPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.creator = User.objects.create_user(username="profile-perf")
        cls.fan = User.objects.create_user(username="profile-perf-fan")
        now = timezone.now()
        cls.posts = [
            FeedPost.objects.create(user=cls.creator, content=f"Post {i}")
            for i in range(23)
        ]
        for post in cls.posts:
            FeedPost.all_objects.filter(pk=post.pk).update(created_at=now)
        cls.pinned = FeedPost.objects.create(
            user=cls.creator, content="Pinned", is_pinned=True,
        )
        cls.private = FeedPost.objects.create(
            user=cls.creator, content="Private", is_public=False,
        )
        cls.paid = FeedPost.objects.create(
            user=cls.creator, content="Paid", is_public=False, is_paid=True,
        )
        cls.deleted = FeedPost.objects.create(
            user=cls.creator, content="Deleted", deleted_at=now,
        )
        PostLike.objects.create(user=cls.fan, post=cls.posts[0])
        PostLike.objects.create(user=cls.creator, post=cls.posts[1])

    def queryset(self, viewer=None):
        return visible_posts_for_viewer(
            FeedPost.objects.filter(user=self.creator),
            viewer or AnonymousUser(), include_official_policy=True,
        )

    def build(self, page=None, viewer=None, paginate=True,
              show_profile_credits=False, language="en"):
        return build_profile_feed(
            self.queryset(viewer), profile_user=self.creator,
            language=language, page_number=page,
            show_profile_credits=show_profile_credits, paginate=paginate,
        )

    def test_all_pages_are_bounded_ordered_and_complete(self):
        result = [self.build(str(i)) for i in (1, 2, 3)]
        ids = [[post.pk for post in row[0]] for row in result]
        self.assertEqual([len(page) for page in ids], [10, 10, 5])
        self.assertEqual(len(set(sum(ids, []))), 25)
        self.assertEqual(set(sum(ids, [])), set(self.queryset().values_list("pk", flat=True)))
        self.assertEqual(ids[0][0], self.pinned.pk)
        self.assertNotIn(self.private.pk, sum(ids, []))
        self.assertNotIn(self.deleted.pk, sum(ids, []))
        self.assertIn(self.paid.pk, sum(ids, []))
        self.assertEqual(PROFILE_FEED_PAGE_SIZE, 10)

    def test_profile_wide_counts_stay_identical_across_pages(self):
        for page in ("1", "2", "3"):
            _, _, count, premium, likes, _ = self.build(page)
            self.assertEqual((count, premium, likes), (25, 1, 2))

    def test_owner_can_see_private_posts(self):
        ids = []
        for page in ("1", "2", "3"):
            posts, _, count, _, _, _ = self.build(page, viewer=self.creator)
            self.assertEqual(count, 26)
            ids.extend(post.pk for post in posts)
        self.assertIn(self.private.pk, ids)
        self.assertNotIn(self.deleted.pk, ids)

    def test_showcase_uses_pinned_posts_even_on_later_pages(self):
        with patch("auctions.profile_feed.select_founder_youtube_post") as select:
            select.return_value = self.pinned
            _, _, _, _, _, showcase = self.build("2", show_profile_credits=True)
        self.assertEqual(showcase.pk, self.pinned.pk)
        self.assertEqual([p.pk for p in select.call_args.kwargs["posts"]], [self.pinned.pk])

    def test_informational_profile_can_remain_unpaginated(self):
        posts, page, count, _, _, _ = self.build(paginate=False)
        self.assertIsNone(page)
        self.assertEqual(len(posts), count)

    def test_invalid_page_falls_back_to_first(self):
        first, _, _, _, _, _ = self.build("1")
        invalid, _, _, _, _, _ = self.build("not-a-page")
        self.assertEqual([p.pk for p in first], [p.pk for p in invalid])

    def test_language_choices_preserve_page_membership(self):
        pages = [
            [p.pk for p in self.build("2", language=language)[0]]
            for language in ("en", "es", "pt")
        ]
        self.assertEqual(pages[0], pages[1])
        self.assertEqual(pages[1], pages[2])
