"""Eligibility for event discovery is independent of historic detail visibility."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from businesses.models import BusinessListing
from .discovery_services import get_discovery_event_count, get_discovery_events
from .event_visibility import public_event_visibility_q
from .fanz_search import _search_events
from .models import DiscoveryHub, Event


class EventVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="Cut11Host")
        cls.hub = DiscoveryHub.objects.create(
            hashtag="cut11music", slug="cut11music", title="Music"
        )
        cls.venue = BusinessListing.objects.create(
            name="Villa Norte", slug="villa-norte", industry="services",
            owner=cls.owner, discovery_hub=cls.hub,
        )
        cls.now = timezone.now()

        def event(title, start, end=None, **options):
            return Event.objects.create(
                title=title, creator=cls.owner, description="Cut11concert",
                business=cls.venue, event_type="music",
                start_at=cls.now + timedelta(hours=start),
                end_at=cls.now + timedelta(hours=end) if end is not None else None,
                **options,
            )

        cls.past = event("Last week", -48, -47)
        cls.current = event("On stage", -2, 2)
        cls.future = event("Next week", 48)
        event("Already started", -1)
        event("Start boundary", 0)
        event("End boundary", -1, 0)
        event("Private draft", 24, is_published=False)
        event("Cancelled", 12, is_cancelled=True)

    def test_only_current_and_future_events_at_exact_boundary(self):
        self.assertEqual(
            set(Event.objects.filter(public_event_visibility_q(self.now))),
            {self.current, self.future},
        )

    def test_lists_discovery_and_search_agree(self):
        for params in ({}, {"business": self.venue.slug}):
            response = self.client.get(reverse("event_list"), params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(list(response.context["events"]), [self.current, self.future])
        self.assertEqual(list(get_discovery_events(self.hub)), [self.current, self.future])
        self.assertEqual(get_discovery_event_count(self.hub), 2)
        hits = _search_events("Cut11concert", 10)
        self.assertEqual({hit["id"] for hit in hits}, {self.current.pk, self.future.pk})

    def test_preserve_historical_detail_and_match_business_counts(self):
        response = self.client.get(reverse("event_detail", args=[self.past.pk]))
        self.assertContains(response, self.past.title)
        self.assertEqual(response.context["event_count"], 2)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("businesses:my_businesses"))
        self.assertEqual(response.context["businesses"].get(pk=self.venue.pk).event_count, 2)
        self.assertTrue(Event.objects.filter(pk=self.past.pk).exists())

    def test_localized_navigation_type_and_editor(self):
        self.client.force_login(self.owner)
        for code, back, music, save in (
            ("en", "Back to Events", "Live Music", "Save changes"),
            ("es", "Volver a Eventos", "Música en vivo", "Guardar cambios"),
            ("pt", "Voltar aos eventos", "Música ao vivo", "Salvar alterações"),
        ):
            with self.subTest(language=code):
                params = {"lang": code}
                listing = self.client.get(reverse("event_list"), params)
                self.assertContains(listing, music)
                detail = self.client.get(reverse("event_detail", args=[self.future.pk]), params)
                self.assertContains(detail, back)
                self.assertContains(detail, music)
                self.assertContains(detail, self.venue.name)
                self.assertContains(detail, self.future.title)
                form = self.client.get(reverse("edit_event", args=[self.future.pk]), params)
                self.assertContains(form, save)
                self.assertContains(form, timezone.localtime(self.future.start_at).strftime("%Y-%m-%dT%H:%M"))
