from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import timezone, translation


class EventPhotoPlacementTests(SimpleTestCase):

    def render_event(self, *, image=True):
        now = timezone.now()

        event = SimpleNamespace(
            id=42,
            creator_id=19,
            creator=SimpleNamespace(
                username="eventorganizer",
                profile=SimpleNamespace(
                    display_name="Event Organizer",
                ),
            ),
            business=None,
            business_id=None,
            title="Community event",
            description="Everyone is welcome.",
            created_at=now,
            display_start_at=now,
            display_end_at=None,
            location="Encarnacion",
            image=(
                SimpleNamespace(url="/media/events/sample.webp")
                if image else None
            ),
        )

        request = SimpleNamespace(user=AnonymousUser())

        return render_to_string(
            "auctions/includes/_event.html",
            {"event": event, "request": request},
        )

    def test_photo_precedes_event_content_in_all_languages(self):
        for language in ("en", "es", "pt"):
            with self.subTest(language=language):
                with translation.override(language):
                    html = self.render_event()

                header = html.index('class="feed-post-header"')
                image = html.index('src="/media/events/sample.webp"')
                title = html.index('class="feed-post-title"')
                content = html.index('class="feed-content"')
                actions = html.index('class="feed-post-actions"')

                self.assertLess(header, image)
                self.assertLess(image, title)
                self.assertLess(title, content)
                self.assertLess(content, actions)
                self.assertEqual(
                    html.count('src="/media/events/sample.webp"'), 1
                )

    def test_event_without_photo_remains_valid(self):
        html = self.render_event(image=False)

        self.assertNotIn('class="feed-image"', html)
        self.assertIn("Community event", html)
        self.assertIn("Everyone is welcome.", html)
        self.assertIn('class="feed-post-actions"', html)
