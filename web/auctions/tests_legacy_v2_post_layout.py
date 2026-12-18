"""Presentation-only tests for authorized legacy V2 endings."""

import copy
import re
from types import SimpleNamespace as NS
from unittest.mock import patch

from django.template import Context, Template
from django.test import SimpleTestCase

from auctions.ai_services.cta_links import campaign_link, creator_dm_link
from auctions.ai_services.legacy_publication_preparation import plan_v2_publication_ending
from auctions.legacy_marketing_presentation import recognize_legacy_v2_ending
from auctions.services import prepare_feed_posts
from auctions.templatetags.post_content import (
    post_body, post_main_caption, render_post_content, render_post_marketing,
)


class LegacyV2PostLayoutTests(SimpleTestCase):
    def fixture(self, kind="creative"):
        username = "LayoutTestCreator"

        for index in range(2000):
            key = f"ai:layout-test:{index}"
            plan = plan_v2_publication_ending(
                username=username, publication_key=key, sequence=1
            )
            actual = plan.kind if plan.kind == "creative" else plan.suffix.campaign
            if actual == kind:
                break
        else:
            self.fail("Could not construct deterministic publication fixture")

        caption = "Image context with @Mia."
        if plan.kind == "creative":
            closer = "↳ 💋❤️😘 A creative ending. XOXO 💕"
            link = creator_dm_link(username)
            marker = "ai_v2_gemma4"
        else:
            closer = "↳ 💋❤️😘 " + plan.suffix.translations["en"] + " XOXO 💕"
            link = campaign_link(plan.suffix.campaign, plan.destination)
            marker = "ai_v2_" + plan.suffix.campaign

        body = caption + "\n\n" + closer + "\n\n" + link
        content = body + "\n\n#Creator #FANZ"
        post = NS(
            pk=101, user_id=202, title="Synthetic post",
            is_paid=False, is_public=True, content=content,
            display_content=content,
            user=NS(username=username, profile=NS(is_platform_account=True)),
            hashtags=NS(all=lambda: []),
        )
        publication = NS(
            status="published", campaign_key=marker, publication_key=key,
            feed_post_id=post.pk, creator_id=post.user_id,
            media_asset_id=None, content=content,
        )
        post.scheduled_publication = publication
        return post, publication, body, caption, link

    def recognize(self, post, publication, body):
        return recognize_legacy_v2_ending(
            post=post, publication=publication, body=body
        )

    def test_supported_canonical_endings_reconstruct_exactly(self):
        for kind in ("creative", "sponsor", "credits", "autopost"):
            with self.subTest(kind=kind):
                post, publication, body, caption, link = self.fixture(kind)
                result = self.recognize(post, publication, body)
                self.assertIsNotNone(result)
                self.assertEqual(result.caption, caption)
                self.assertEqual(result.caption + "\n\n" + result.suffix, body)
                self.assertTrue(result.suffix.endswith(link))
                self.assertEqual(result.promotional_token, "")

    def test_localized_labels_preserve_approved_destination(self):
        post, publication, _, _, link = self.fixture()
        destination = re.fullmatch(r"\[[^\]]+\]\(([^)]+)\)", link).group(1)

        for language, label in (("es", "Envíame un mensaje"), ("pt", "Envie uma mensagem")):
            with self.subTest(language=language):
                body = (
                    "Contexto de imagen @Mia.\n\n"
                    "↳ 💋❤️😘 Mensaje localizado. XOXO 💕\n\n"
                    f"[{label}]({destination})"
                )
                result = self.recognize(post, publication, body)
                self.assertIsNotNone(result)
                self.assertEqual(result.caption + "\n\n" + result.suffix, body)

    def test_provenance_and_structure_fail_closed(self):
        post, publication, body, _, link = self.fixture()

        cases = (
            ("post", "is_paid", True),
            ("post", "is_public", False),
            ("post", "content", "edited canonical content"),
            ("publication", "status", "queued"),
            ("publication", "campaign_key", "ai_v2_founder"),
            ("publication", "publication_key", "manual:1"),
            ("publication", "feed_post_id", 999),
            ("publication", "creator_id", 999),
            ("publication", "media_asset_id", 999),
            ("publication", "content", "different snapshot"),
        )
        for target, field, value in cases:
            with self.subTest(target=target, field=field):
                p, pub = copy.deepcopy((post, publication))
                setattr(p if target == "post" else pub, field, value)
                self.assertIsNone(self.recognize(p, pub, body))

        unauthorized = copy.deepcopy(post)
        unauthorized.user.profile.is_platform_account = False
        self.assertIsNone(self.recognize(unauthorized, publication, body))
        self.assertIsNone(self.recognize(post, None, body))
        self.assertIsNone(self.recognize(post, publication, body + "\n\nAI commentary"))
        self.assertIsNone(self.recognize(
            post, publication, body.replace(link, "[DM](/wrong-recipient/)")
        ))
        self.assertIsNone(self.recognize(
            post, publication, body.replace("↳ 💋❤️😘 ", "")
        ))

    def test_shared_layout_and_ordinary_rendering(self):
        post, publication, body, caption, link = self.fixture()
        post.legacy_marketing_presentation = self.recognize(post, publication, body)

        layout = Template(
            '{% load post_content %}'
            '{{ post|post_main_caption|render_post_content }}'
            '<div id="test-media">MEDIA</div>'
            '{% include "auctions/includes/_post_marketing_suffix.html" %}'
            '{% include "auctions/includes/_post_hashtags.html" %}'
        )
        html = layout.render(Context({"post": post, "language": "en"}))

        self.assertLess(html.index(caption.split(" @")[0]), html.index('id="test-media"'))
        self.assertLess(html.index('id="test-media"'), html.index('class="post-marketing-suffix"'))
        self.assertLess(html.index('class="post-marketing-suffix"'), html.index('class="post-tags"'))
        self.assertEqual(html.count("DM Me Now!"), 1)
        self.assertIn("/auctions/mention/Mia/", html)
        self.assertEqual(
            str(render_post_marketing(post)),
            str(render_post_content(post.legacy_marketing_presentation.suffix)),
        )
        self.assertEqual(post.content, body + "\n\n#Creator #FANZ")
        self.assertEqual(post_main_caption(post), caption)

    def test_service_prepares_localized_presentation_without_writes(self):
        post, publication, body, caption, link = self.fixture()
        translated = body.replace(caption, "Contexto localizado @Mia.")
        post.translations = NS(all=lambda: [
            NS(language="es", title="", content=translated, image=None)
        ])

        with patch("django.db.models.prefetch_related_objects") as prefetch:
            prepared = prepare_feed_posts([post], language="es")[0]

        self.assertEqual(prefetch.call_count, 2)
        self.assertEqual(prepared.display_content, translated)
        self.assertEqual(prepared.legacy_marketing_presentation.caption, "Contexto localizado @Mia.")
        self.assertEqual(post.content, body + "\n\n#Creator #FANZ")
        self.assertEqual(publication.content, post.content)
        self.assertEqual(post_body(prepared.display_content), translated)
