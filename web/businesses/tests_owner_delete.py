from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from auctions.event_visibility import public_event_visibility_q
from auctions.models import Event
from businesses.models import (
    BusinessListing,
    BusinessListingTransfer,
    BusinessUpdate,
)


class OwnerDeletionTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="delete-owner")
        self.other = User.objects.create_user(username="delete-other")

        self.business = BusinessListing.objects.create(
            name="Owner Test Business",
            industry="services",
            owner=self.owner,
            is_claimed=True,
        )

        self.unrelated = BusinessListing.objects.create(
            name="Unrelated Business",
            industry="services",
            owner=self.other,
        )

        self.update = BusinessUpdate.objects.create(
            business=self.business,
            author=self.owner,
            title="Test Update",
            body="Preserved business history",
            scheduled_for=timezone.now(),
        )

        self.event = Event.objects.create(
            creator=self.owner,
            business=self.business,
            title="Test Event",
            description="Preserved event history",
            start_at=timezone.now() + timedelta(days=1),
        )

        self.url = reverse(
            "businesses:delete",
            args=[self.business.slug],
        )

    def test_owner_can_archive_business(self):
        self.client.force_login(self.owner)
        response = self.client.post(self.url)

        self.assertRedirects(
            response,
            reverse("businesses:my_businesses"),
            fetch_redirect_response=False,
        )

        self.business.refresh_from_db()
        self.unrelated.refresh_from_db()

        self.assertFalse(self.business.is_active)
        self.assertTrue(self.unrelated.is_active)
        self.assertTrue(
            BusinessUpdate.objects.filter(pk=self.update.pk).exists()
        )
        self.assertTrue(Event.objects.filter(pk=self.event.pk).exists())

        self.assertFalse(
            Event.objects.filter(public_event_visibility_q())
            .filter(pk=self.event.pk).exists()
        )

        self.assertRedirects(
            self.client.get(reverse("businesses:detail", args=[self.business.slug])),
            "https://fanz.to/auctions/tag/404/",
            fetch_redirect_response=False,
        )

        self.assertRedirects(
            self.client.get(reverse("event_detail", args=[self.event.pk])),
            "https://fanz.to/auctions/tag/404/",
            fetch_redirect_response=False,
        )

    def test_non_owner_cannot_archive(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.url).status_code, 404)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_get_cannot_archive(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_anonymous_cannot_archive(self):
        self.assertEqual(self.client.post(self.url).status_code, 302)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_csrf_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post(self.url).status_code, 403)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_pending_transfer_blocks_archive(self):
        BusinessListingTransfer.objects.create(
            business=self.business,
            sender=self.owner,
            recipient=self.other,
        )

        self.client.force_login(self.owner)
        self.client.post(self.url)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_event_deletion_owner_only(self):
        url = reverse("delete_event", args=[self.event.pk])

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url).status_code, 404)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(url).status_code, 302)

        self.assertFalse(Event.objects.filter(pk=self.event.pk).exists())
        self.assertTrue(
            BusinessListing.objects.filter(pk=self.business.pk).exists()
        )

    def test_update_deletion_owner_only(self):
        url = reverse(
            "businesses:delete_update",
            args=[self.business.slug, self.update.pk],
        )

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url).status_code, 404)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(url).status_code, 302)

        self.assertFalse(
            BusinessUpdate.objects.filter(pk=self.update.pk).exists()
        )
        self.assertTrue(
            BusinessListing.objects.filter(pk=self.business.pk).exists()
        )

    def test_event_feed_delete_button_visibility(self):
        from types import SimpleNamespace
        from django.template.loader import render_to_string

        url = reverse("delete_event", args=[self.event.pk])

        for user, expected in (
            (self.owner, True),
            (self.other, False),
        ):
            html = render_to_string(
                "auctions/includes/_event.html",
                {
                    "event": self.event,
                    "request": SimpleNamespace(user=user),
                    "csrf_token": "synthetic-test-token",
                },
            )
            self.assertEqual(url in html, expected)

    def test_update_feed_delete_button_visibility(self):
        from types import SimpleNamespace
        from django.template.loader import render_to_string

        self.update.image.name = "business_updates/test.webp"

        url = reverse(
            "businesses:delete_update",
            args=[self.business.slug, self.update.pk],
        )

        for user, expected in (
            (self.owner, True),
            (self.other, False),
        ):
            html = render_to_string(
                "auctions/includes/_business_update.html",
                {
                    "update": self.update,
                    "request": SimpleNamespace(user=user),
                    "csrf_token": "synthetic-test-token",
                },
            )
            self.assertEqual(url in html, expected)
