from types import SimpleNamespace
from unittest.mock import patch

from django.template import Context, Template
from django.template.loader import get_template
from django.test import SimpleTestCase
from django.utils import timezone

from auctions.ai_services.autopost_links import (
    resolve_campaign_destination,
)
from auctions.autopost_public_presentation import (
    recognize_public_autopost_ending,
)
from auctions.services import prepare_feed_posts
from auctions.templatetags.post_content import (
    post_main_caption,
    post_marketing_suffix,
    render_post_marketing,
)


class PublicAutoPostPresentationTests(SimpleTestCase):

    def fixture(self, campaign=""):
        tags = ["yoga", "balance", "calm", "wellness", "fitness", "selfcare"]

        suffixes = {
            "en": "🌿 Make time for yourself.",
            "es": "🌿 Dedica tiempo a ti.",
            "pt": "🌿 Reserve um tempo para você.",
        }

        captions = {
            "en": "A moment to breathe.",
            "es": "Un momento para respirar.",
            "pt": "Um momento para respirar.",
        }

        destination = ""

        if campaign:
            destination = resolve_campaign_destination(
                campaign=campaign,
                custom_url=(
                    "https://example.com/"
                    if campaign == "custom" else None
                ),
            ).url

        drafts = {}

        for language in captions:
            body = captions[language] + "\n" + suffixes[language]

            if destination:
                body += "\n" + destination

            body += "\n\n" + " ".join("#" + tag for tag in tags)

            drafts[language] = {
                "title": "Title",
                "content": body,
            }

        publication = SimpleNamespace(
            billing_mode="pay_per_post",
            status="published",
            feed_post_id=42,
            configuration=SimpleNamespace(account_id=97),
            published_at=timezone.now(),
            personality="friendly",
            translations=drafts,
            suffix_translations=suffixes,
            reserved_hashtags=tags,
            campaign=campaign,
            destination_url=destination,
        )

        rows = [
            SimpleNamespace(
                language=language,
                title=draft["title"],
                content=draft["content"],
                image=None,
            )
            for language, draft in drafts.items()
        ]

        post = SimpleNamespace(
            pk=42,
            user_id=97,
            user=SimpleNamespace(username="yoga"),
            is_paid=False,
            is_public=True,
            title="Title",
            content=drafts["en"]["content"],
            display_content=drafts["en"]["content"],
            translations=SimpleNamespace(all=lambda: rows),
            scheduled_publication=None,
            autopost_publication=publication,
        )

        return post, publication, captions

    @patch("django.db.models.prefetch_related_objects")
    def test_organic_caption_and_closer_in_all_languages(self, prefetch):
        post, publication, captions = self.fixture()

        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                prepare_feed_posts([post], language=language)

                self.assertEqual(
                    post_main_caption(post),
                    captions[language],
                )
                self.assertEqual(
                    post_marketing_suffix(post),
                    "↳ " + publication.suffix_translations[language],
                )

    @patch("django.db.models.prefetch_related_objects")
    def test_four_campaigns_render_links_below_image(self, prefetch):
        for campaign in ("founder", "credits", "autopost", "custom"):
            with self.subTest(campaign=campaign):
                post, publication, captions = self.fixture(campaign)

                for language in ("en", "es", "pt"):
                    prepare_feed_posts([post], language=language)

                    template = Template(
                        "{% load post_content %}"
                        "{{ post|post_main_caption }}"
                        '<img id="image-sentinel">'
                        '{% include "auctions/includes/_post_marketing_suffix.html" %}'
                    )

                    html = template.render(Context({"post": post}))
                    closer = publication.suffix_translations[language]

                    self.assertLess(
                        html.index(captions[language]),
                        html.index("image-sentinel"),
                    )
                    self.assertLess(
                        html.index("image-sentinel"),
                        html.index(closer),
                    )
                    self.assertIn(
                        'href="' + publication.destination_url + '"',
                        html,
                    )
                    self.assertEqual(html.count(closer), 1)
                    self.assertNotIn("XOXO", html)

    def test_edited_or_unverified_post_fails_closed(self):
        for change in ("edited", "unpublished", "wrong_owner", "paid"):
            with self.subTest(change=change):
                post, publication, _ = self.fixture()

                if change == "edited":
                    post.display_content = "Edited post"
                elif change == "unpublished":
                    publication.status = "ready"
                elif change == "wrong_owner":
                    publication.configuration.account_id = 999
                elif change == "paid":
                    post.is_paid = True

                self.assertIsNone(
                    recognize_public_autopost_ending(
                        post=post,
                        publication=publication,
                    )
                )

    def test_legacy_presentation_still_supported(self):
        post, _, _ = self.fixture()

        post.public_autopost_presentation = None
        post.legacy_marketing_presentation = SimpleNamespace(
            caption="Legacy caption",
            suffix="Legacy ending",
            promotional_token="",
        )

        self.assertEqual(post_main_caption(post), "Legacy caption")
        self.assertIn("Legacy ending", render_post_marketing(post))

    def test_existing_community_template_order_preserved(self):
        source = get_template(
            "auctions/includes/_feed_post.html"
        ).template.source

        caption = source.index("youtube_post_caption")
        media = source.index("_post_media.html", caption)
        suffix = source.index("_post_marketing_suffix.html", media)
        hashtags = source.index("_post_hashtags.html", suffix)

        self.assertLess(caption, media)
        self.assertLess(media, suffix)
        self.assertLess(suffix, hashtags)



from django.test import TestCase
from auctions import tests_autopost_public_payments as payment_fixtures
from auctions.ai_services.autopost_finalization import publish_ready_autopost
from auctions.models import FeedPost


class PublicAutoPostPresentationDatabaseTests(TestCase):

    setUp = payment_fixtures.PublicAutoPostPaymentTests.setUp
    make_publication = payment_fixtures.PublicAutoPostPaymentTests.make_publication

    def test_actual_publication_and_both_feed_loading_paths(self):
        publication = self.publication

        captions = {
            "en": "A moment to breathe.",
            "es": "Un momento para respirar.",
            "pt": "Um momento para respirar.",
        }

        suffixes = {
            "en": "🌿 Make time for yourself.",
            "es": "🌿 Dedica tiempo a ti.",
            "pt": "🌿 Reserve um tempo para você.",
        }

        destination = resolve_campaign_destination(
            campaign="founder"
        ).url

        hashtag_line = " ".join(
            "#" + tag
            for tag in publication.reserved_hashtags
        )

        publication.personality = "friendly"
        publication.campaign = "founder"
        publication.destination_url = destination
        publication.suffix_translations = suffixes

        publication.translations = {
            language: {
                "title": "A peaceful moment",
                "content": (
                    chr(10).join([
                        captions[language],
                        suffixes[language],
                        destination,
                    ])
                    + chr(10) * 2
                    + hashtag_line
                ),
            }
            for language in captions
        }

        publication.save()

        post = publish_ready_autopost(publication.pk)

        self.assertEqual(post.hashtags.count(), 6)

        for language in captions:
            for use_queryset in (True, False):
                with self.subTest(
                    language=language,
                    queryset=use_queryset,
                ):
                    if use_queryset:
                        posts = FeedPost.objects.filter(pk=post.pk)
                    else:
                        posts = [
                            FeedPost.objects.get(pk=post.pk)
                        ]

                    with self.assertNumQueries(
                        3 if use_queryset else 7
                    ):
                        prepared = prepare_feed_posts(
                            posts,
                            language=language,
                        )[0]

                    self.assertEqual(
                        post_main_caption(prepared),
                        captions[language],
                    )

                    self.assertIsNotNone(
                        prepared.public_autopost_presentation
                    )

                    self.assertIn(
                        suffixes[language],
                        post_marketing_suffix(prepared),
                    )

                    self.assertIn(
                        'href="' + destination + '"',
                        render_post_marketing(prepared),
                    )
