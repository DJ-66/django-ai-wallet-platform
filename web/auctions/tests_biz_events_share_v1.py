from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import translation


class ShareLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "a":
            href = attrs.get("href", "")
            self.links[urlsplit(href).netloc] = href


class BizEventsShareV1Tests(SimpleTestCase):
    template = "includes/_biz_event_share.html"

    def render(self, language="en", image="/media/cover.jpg"):
        with translation.override(language):
            return render_to_string(
                self.template,
                {
                    "share_path": "/auctions/events/10/",
                    "share_title": "Xpats & Friends",
                    "share_image": (
                        SimpleNamespace(url=image) if image else None
                    ),
                    "request": SimpleNamespace(
                        GET={
                            "lang": language,
                            "private": "do-not-share",
                            "comments_page": "3",
                        }
                    ),
                },
            )

    def test_localized_share_controls(self):
        for language, label, copy in (
            ("en", "Share", "Copy Link"),
            ("es", "Compartir", "Copiar enlace"),
            ("pt", "Compartilhar", "Copiar link"),
        ):
            with self.subTest(language=language):
                html = self.render(language)

                self.assertIn(label, html)
                self.assertIn(copy, html)
                self.assertIn("WhatsApp", html)
                self.assertIn("Telegram", html)
                self.assertIn("Pinterest", html)

    def test_share_links_use_canonical_public_url(self):
        html = self.render("es")
        parser = ShareLinks()
        parser.feed(html)

        expected = "https://fanz.to/auctions/events/10/?lang=es"

        telegram = parse_qs(urlsplit(parser.links["t.me"]).query)
        whatsapp = parse_qs(urlsplit(parser.links["wa.me"]).query)
        pinterest = parse_qs(
            urlsplit(parser.links["www.pinterest.com"]).query
        )

        self.assertEqual(telegram["url"], [expected])
        self.assertEqual(telegram["text"], ["Xpats & Friends"])
        self.assertEqual(whatsapp["text"], [
            "Xpats & Friends " + expected
        ])
        self.assertEqual(pinterest["url"], [expected])
        self.assertEqual(
            pinterest["media"],
            ["https://fanz.to/media/cover.jpg"],
        )

        self.assertNotIn("do-not-share", html)
        self.assertNotIn("comments_page", html)

    def test_pinterest_requires_public_local_cover(self):
        for image in (
            None,
            "//external.example/image.jpg",
            "https://external.example/image.jpg",
        ):
            with self.subTest(image=image):
                parser = ShareLinks()
                parser.feed(self.render(image=image))

                self.assertNotIn(
                    "www.pinterest.com", parser.links
                )
                self.assertIn("wa.me", parser.links)
                self.assertIn("t.me", parser.links)

    def test_component_only_in_approved_detail_templates(self):
        root = Path(__file__).resolve().parent.parent
        templates = root / "templates"

        references = {
            str(p.relative_to(root))
            for p in templates.rglob("*.html")
            if p.name != "_biz_event_share.html"
            and "includes/_biz_event_share.html" in p.read_text()
        }

        self.assertEqual(
            references,
            {
                "templates/auctions/events/event_detail.html",
                "templates/businesses/business_detail.html",
            },
        )
