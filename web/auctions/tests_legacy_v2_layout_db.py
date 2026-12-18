"""Database-backed presentation tests using synthetic records only."""

import re

from django.contrib.auth import get_user_model
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from auctions.ai_services.cta_links import campaign_link, creator_dm_link
from auctions.ai_services.legacy_publication_preparation import plan_v2_publication_ending
from auctions.models import (
    BidWallet, FeedPost, FeedPostMedia, FeedPostTranslation,
    ScheduledPublication, UserProfile,
)
from auctions.services import prepare_feed_posts
from auctions.templatetags.post_content import post_body, render_post_marketing


class LegacyV2LayoutDatabaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.creator = User.objects.create_user(username="LayoutDBCreator")
        cls.viewer = User.objects.create_user(username="LayoutDBViewer")
        UserProfile.objects.update_or_create(
            user=cls.creator, defaults={"is_platform_account": True}
        )
        BidWallet.objects.create(user=cls.creator, credits=0)
        cls.posts = {}

        for kind in ("creative", "sponsor", "credits", "autopost"):
            for index in range(2000):
                key = f"ai:layout-db:{index}"
                plan = plan_v2_publication_ending(
                    username=cls.creator.username,
                    publication_key=key,
                    sequence=1,
                )
                actual = plan.kind if plan.kind == "creative" else plan.suffix.campaign
                if actual == kind:
                    break
            else:
                raise AssertionError("Could not construct deterministic fixture")

            if kind == "creative":
                closer = "↳ 💋❤️😘 Synthetic creative ending. XOXO 💕"
                link = creator_dm_link(cls.creator.username)
                marker = "ai_v2_gemma4"
            else:
                closer = "↳ 💋❤️😘 " + plan.suffix.translations["en"] + " XOXO 💕"
                link = campaign_link(plan.suffix.campaign, plan.destination)
                marker = "ai_v2_" + kind

            target = re.fullmatch(r"\[[^\]]+\]\(([^)]+)\)", link).group(1)
            caption = f"Image-context-{kind}-en"
            content = caption + "\n\n" + closer + "\n\n" + link + "\n\n#Creator #FANZ"

            post = FeedPost.objects.create(
                user=cls.creator, title=f"Title-{kind}", content=content,
                is_public=True, is_paid=False,
            )
            FeedPostMedia.objects.create(
                post=post, file=f"feed/layout-{kind}.jpg", media_type="image"
            )
            ScheduledPublication.objects.create(
                creator=cls.creator, publication_key=key,
                campaign_key=marker, content=content,
                scheduled_for=timezone.now(), published_at=timezone.now(),
                status="published", feed_post=post,
            )

            for language in ("en", "es", "pt"):
                if language == "en":
                    translated = content
                else:
                    translated = (
                        f"Image-context-{kind}-{language}\n\n"
                        "↳ 💋❤️😘 Localized ending. XOXO 💕\n\n"
                        f"[Localized CTA]({target})\n\n#Creator #FANZ"
                    )
                FeedPostTranslation.objects.create(
                    post=post, language=language,
                    title=post.title, content=translated,
                )

            cls.posts[kind] = {"id": post.pk, "target": target}

    def prepare(self, ids, language):
        return prepare_feed_posts(
            FeedPost.objects.filter(pk__in=ids).order_by("pk"),
            language=language,
        )

    def test_real_preparation_is_bounded_and_does_not_rewrite_content(self):
        ids = [entry["id"] for entry in self.posts.values()]
        before_posts = list(
            FeedPost.objects.filter(pk__in=ids).order_by("pk")
            .values_list("pk", "content")
        )
        before_translations = list(
            FeedPostTranslation.objects.filter(post_id__in=ids)
            .order_by("post_id", "language")
            .values_list("post_id", "language", "content")
        )

        query_counts = []
        for size in (1, len(ids)):
            with CaptureQueriesContext(connection) as queries:
                prepared = self.prepare(ids[:size], "es")
                preparation_count = len(queries)
                for post in prepared:
                    self.assertIsNotNone(post.legacy_marketing_presentation)
                    render_post_marketing(post)
                self.assertEqual(len(queries), preparation_count)
                query_counts.append(preparation_count)

        self.assertEqual(query_counts[0], query_counts[1])

        for language in ("en", "es", "pt"):
            for post in self.prepare(ids, language):
                presentation = post.legacy_marketing_presentation
                self.assertIsNotNone(presentation)
                self.assertEqual(
                    presentation.caption + "\n\n" + presentation.suffix,
                    post_body(post.display_content),
                )

        self.assertEqual(
            before_posts,
            list(FeedPost.objects.filter(pk__in=ids).order_by("pk")
                 .values_list("pk", "content")),
        )
        self.assertEqual(
            before_translations,
            list(FeedPostTranslation.objects.filter(post_id__in=ids)
                 .order_by("post_id", "language")
                 .values_list("post_id", "language", "content")),
        )

    def test_actual_feed_component_order_and_links_in_three_languages(self):
        request = RequestFactory().get("/auctions/feed/", HTTP_HOST="localhost")
        request.user = self.viewer

        for kind, entry in self.posts.items():
            for language in ("en", "es", "pt"):
                with self.subTest(kind=kind, language=language):
                    post = self.prepare([entry["id"]], language)[0]
                    html = render_to_string(
                        "auctions/includes/_feed_post.html",
                        {
                            "post": post, "request": request,
                            "language": language, "unlocked_post_ids": [],
                        },
                    )

                    title = html.index(f"Title-{kind}")
                    caption = html.index(f"Image-context-{kind}-{language}")
                    image = html.index(f"layout-{kind}.jpg")
                    suffix = html.index('class="post-marketing-suffix"')
                    link = html.index(f'href="{entry["target"]}"', suffix)
                    tags = html.index('class="post-tags"', link)
                    tips = html.index('class="feed-tip-group"', tags)
                    sharing = html.index("share-post-btn", tips)

                    self.assertLess(title, caption)
                    self.assertLess(caption, image)
                    self.assertLess(image, suffix)
                    self.assertLess(suffix, link)
                    self.assertLess(link, tags)
                    self.assertLess(tags, tips)
                    self.assertLess(tips, sharing)


    def test_profile_and_detail_endpoints_keep_image_before_cta(self):
        entry = self.posts["creative"]

        for language in ("en", "es", "pt"):
            for path in (
                "/LayoutDBCreator/",
                f'/auctions/feed/post/{entry["id"]}/',
            ):
                with self.subTest(language=language, path=path):
                    response = self.client.get(
                        path, {"lang": language}, secure=True
                    )
                    self.assertEqual(response.status_code, 200)
                    html = response.content.decode("utf-8")

                    title = html.index("Title-creative")
                    caption = html.index(
                        f"Image-context-creative-{language}", title
                    )
                    image = html.index("layout-creative.jpg", caption)
                    suffix = html.index(
                        'class="post-marketing-suffix"', image
                    )
                    link = html.index(
                        f'href="{entry["target"]}"', suffix
                    )
                    tags = html.index('class="post-tags"', link)

                    self.assertLess(title, caption)
                    self.assertLess(caption, image)
                    self.assertLess(image, suffix)
                    self.assertLess(suffix, link)
                    self.assertLess(link, tags)

